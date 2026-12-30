"""Small Azure DevOps REST client for the phx-test-case-generation command, signed in with the Azure CLI.

Copied from phx-qa's ado.py and extended. The command line below is phx-qa's. The
functions under "Library" are what workspace.py calls: wiki pages and attachments,
work items, test plans and suites. Every call is a direct REST call to the one
configured organization.

Standard library only. The token comes from `az account get-access-token`, is
fetched for every call, lives in memory only, and is never printed, logged,
written or put in an error message.

Output: JSON on stdout. Errors: one plain line on stderr, exit code 1.
"""
import argparse
import base64
import html
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

import os

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "ado-config.json"
ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
API = "7.1"

MSG_SIGN_IN = "Sign in first: run az login"
MSG_BAD_ORG = "The ADO organization must be an https:// URL with a host and no user info, query or fragment"
MSG_REFUSED = "ADO refused the sign-in: run az login with your work account"


class AdoError(Exception):
    """An error whose message is safe to show (never holds the token)."""

    status = None
    headers = None


def get_token(run=subprocess.run):
    az = shutil.which("az") or "az"
    args = [az, "account", "get-access-token", "--resource", ADO_RESOURCE,
            "--query", "accessToken", "-o", "tsv"]
    try:
        res = run(args, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        raise AdoError(MSG_SIGN_IN) from None
    token = (res.stdout or "").strip()
    if res.returncode != 0 or not token:
        raise AdoError(MSG_SIGN_IN)
    return token


def org_url():
    org = os.environ.get("PHX_ADO_ORG")
    if not org:
        try:
            org = json.loads(CONFIG.read_text(encoding="utf-8"))["organization"]
        except (OSError, ValueError, KeyError):
            raise AdoError("ado-config.json is missing or has no organization") from None
    org = str(org).strip().rstrip("/")
    try:
        p = urlsplit(org)
        host, bad = p.hostname, (p.username is not None or p.password is not None)
    except ValueError:
        raise AdoError(MSG_BAD_ORG) from None
    if (p.scheme != "https" or not host or bad or p.query or p.fragment
            or "#" in org or "?" in org or "@" in org):
        raise AdoError(MSG_BAD_ORG)
    return org


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _default_opener(method, url, headers, body):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    director = urllib.request.build_opener(_NoRedirect)
    try:
        with director.open(req, timeout=60) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def _error_message(status, body, token):
    msg = ""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
        if isinstance(data, dict):
            msg = str(data.get("message") or "")
    except ValueError:
        pass
    if not msg:
        msg = "ADO returned HTTP %d" % status
    if token:
        msg = msg.replace(token, "***")
    return " ".join(msg.split())[:500]


def _build_url(base, path, query=None):
    url = base + path
    if query:
        url += "?" + urlencode(query, quote_via=quote, safe="$,/")
    return url


def request(method, path, *, query=None, body=None, headers=None, opener=None,
            token_source=get_token):
    """Call org_url() + path. Returns (status, response headers lowercased, body bytes)."""
    if (not isinstance(path, str) or not path.startswith("/") or "//" in path
            or "://" in path or "\\" in path):
        raise AdoError("Refused: only paths on the configured ADO organization are allowed")
    base = org_url()
    token = token_source()
    url = _build_url(base, path, query)
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    hdrs["Authorization"] = "Bearer " + token
    try:
        status, rheaders, rbody = (opener or _default_opener)(method, url, hdrs, body)
    except Exception as e:  # never echo the exception text: it could hold request details
        raise AdoError("Could not reach ADO (%s)" % type(e).__name__) from None
    rheaders = {str(k).lower(): v for k, v in (rheaders or {}).items()}
    if status in (401, 203) or 300 <= status < 400:
        raise AdoError(MSG_REFUSED)
    if status >= 400:
        err = AdoError(_error_message(status, rbody or b"", token))
        err.status, err.headers = status, rheaders
        raise err
    return status, rheaders, rbody


def _json(body):
    try:
        return json.loads(body.decode("utf-8")) if body else {}
    except ValueError:
        raise AdoError("ADO returned a response that is not JSON") from None


def _seg(value):
    return quote(str(value), safe="")


def _digits(v):
    return v.isascii() and v.isdigit()


def cmd_whoami(a, **kw):
    _, _, body = request("GET", "/_apis/connectionData",
                         query={"api-version": "7.1-preview"}, **kw)
    user = _json(body).get("authenticatedUser") or {}
    return {"name": user.get("providerDisplayName")}


def cmd_work_item(a, **kw):
    if not _digits(a.id):
        raise AdoError("Work item id must be a number")
    q = {}
    if a.relations:
        q["$expand"] = "relations"
    q["api-version"] = API
    _, _, body = request("GET", "/_apis/wit/workitems/" + a.id, query=q, **kw)
    return _json(body)


def cmd_work_items(a, **kw):
    ids = [i.strip() for i in a.ids.split(",")]
    if not ids or not all(_digits(i) for i in ids):
        raise AdoError("Work item ids must be numbers separated by commas")
    # ADO reads at most 200 work items per call: read larger lists in batches
    value = []
    for start in range(0, len(ids), 200):
        _, _, body = request("GET", "/_apis/wit/workitems",
                             query={"ids": ",".join(ids[start:start + 200]), "api-version": API}, **kw)
        value.extend(_json(body).get("value") or [])
    return {"count": len(value), "value": value}


def cmd_comments(a, **kw):
    if not _digits(a.id):
        raise AdoError("Work item id must be a number")
    if not (_digits(a.top) and int(a.top) > 0):
        raise AdoError("The --top value must be a whole number above 0")
    path = "/%s/_apis/wit/workItems/%s/comments" % (_seg(a.project), a.id)
    q = {"$top": str(int(a.top)), "order": "desc", "api-version": "7.1-preview.4"}
    _, _, body = request("GET", path, query=q, **kw)
    out = []
    for c in _json(body).get("comments") or []:
        out.append({"id": c.get("id"), "text": c.get("text"),
                    "createdBy": (c.get("createdBy") or {}).get("displayName"),
                    "createdDate": c.get("createdDate")})
    return out


def _wiki_path(a):
    return "/%s/_apis/wiki/wikis/%s/pages" % (_seg(a.project), _seg(a.wiki))


MSG_PATH = "The --path value must start with /. In Git Bash, set MSYS_NO_PATHCONV=1"
MSG_NO_SLASH = "The --path value must be a wiki path starting with / (for example /Feature 1/FRD 1)"


def _check_path(value):
    """A wiki path starts with /. Git Bash rewrites a leading-slash argument into a
    Windows path (C:/Program Files/Git/...) unless MSYS_NO_PATHCONV=1 is set."""
    if re.match(r"^[A-Za-z]:[/\\]", value):
        raise AdoError(MSG_PATH)
    if not value.startswith("/"):
        raise AdoError(MSG_NO_SLASH)
    return value


def _write_out(out, data):
    """Write a download's bytes unchanged, creating its folder (a fresh wiki-copy/) first."""
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    except OSError:
        raise AdoError("Could not write the file: " + str(out)) from None


def _decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise AdoError("The file is not UTF-8 text") from None


def cmd_wiki_pages(a, **kw):
    _check_path(a.path)
    q = {"path": a.path}
    if a.one_level:
        q["recursionLevel"] = "oneLevel"
    q.update({"includeContent": "true", "api-version": API})
    _, _, body = request("GET", _wiki_path(a), query=q, **kw)
    return _json(body)


def cmd_wiki_page(a, **kw):
    _check_path(a.path)
    out = Path(a.out) if a.out else None
    if out is not None and out.exists() and not a.replace:
        raise AdoError("The file already exists: pass --replace to overwrite it")
    q = {"path": a.path, "includeContent": "true", "api-version": API}
    _, headers, body = request("GET", _wiki_path(a), query=q, **kw)
    content = _json(body).get("content", "")
    if out is None:
        return {"content": content, "version": headers.get("etag")}
    # The page's exact bytes, for classify and the answers fingerprint: no newline translation.
    data = str(content).encode("utf-8")
    _write_out(out, data)
    return {"version": headers.get("etag"), "size": len(data), "out": str(out)}


def cmd_wiki_attachment(a, **kw):
    name = a.name
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or name != name.strip()):
        raise AdoError("Attachment name must be a plain file name")
    out = Path(a.out)
    if out.exists() and not a.replace:
        raise AdoError("The file already exists: pass --replace to overwrite it")
    _, _, body = request("GET", "/%s/_apis/wiki/wikis/%s" % (_seg(a.project), _seg(a.wiki)),
                         query={"api-version": API}, **kw)
    repo = _json(body).get("repositoryId")
    if not repo:
        raise AdoError("ADO did not return the wiki's repository id")
    _, _, data = request("GET", "/%s/_apis/git/repositories/%s/items" % (_seg(a.project), _seg(repo)),
                         query={"path": "/.attachments/" + name, "download": "true",
                                "api-version": API},
                         headers={"Accept": "application/octet-stream"}, **kw)
    data = data or b""
    _write_out(out, data)
    return {"name": name, "size": len(data), "out": str(out)}


def _read_file(path):
    try:
        return Path(path).read_bytes()
    except OSError:
        raise AdoError("Could not read the file: " + str(path)) from None


def _write(a, method, path, summary, *, query=None, headers=None, body=None, **kw):
    """Dry run unless --yes: print what would be sent, send nothing, fetch no token."""
    if not a.yes:
        return {"dry_run": True, "method": method,
                "url": _build_url(org_url(), path, query), "summary": summary}
    return request(method, path, query=query, headers=headers, body=body, **kw)


def _json_body(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _need_id(res, what):
    new_id = _json(res[2]).get("id")
    if new_id is None:
        raise AdoError("ADO did not return the %s id: check ADO before retrying" % what)
    return new_id


def cmd_wiki_put(a, **kw):
    if a.version and re.search(r"[\r\n]", a.version):
        raise AdoError("The --version value must be one line: pass the version exactly as wiki-page printed it")
    _check_path(a.path)
    content = _decode(_read_file(a.file))
    path = _wiki_path(a)
    q = {"path": a.path, "api-version": API}
    version = a.version
    # PowerShell 5.1 strips the quotes from --version '"abc"': put them back
    if version and not (version.startswith('"') or version.startswith('W/"')):
        version = '"%s"' % version
    summary = {"path": a.path, "content_length": len(content),
               "version": version or "none: creates a new page"}
    if not a.yes:
        return _write(a, "PUT", path, summary, query=q)
    headers = {"Content-Type": "application/json"}
    if version:
        headers["If-Match"] = version
    else:
        try:
            request("GET", path, query=q, **kw)
        except AdoError as e:
            if e.status != 404:
                raise
        else:
            raise AdoError("The page already exists: read it first with wiki-page "
                           "and pass its version with --version")
    try:
        _, rh, body = request("PUT", path, query=q, headers=headers,
                              body=_json_body({"content": content}), **kw)
    except AdoError as e:
        if e.status == 412 or (e.status == 409 and a.version):
            newer = (e.headers or {}).get("etag")
            raise AdoError("The page changed since it was read" +
                           (". Newer version: " + newer if newer else "")) from None
        raise
    etag = rh.get("etag")
    if not etag:
        raise AdoError("The page was saved but ADO returned no version: read the page again "
                       "with wiki-page before the next update")
    return {"version": etag, "path": _json(body).get("path", a.path)}


def _html_link(a, apath):
    """The HTML view row's link: a download of the attachment. The wiki shows an
    /.attachments/ link as raw text, never as a page, so the link downloads the file
    for the reader to open in a browser. A project wiki's ID is its repository's ID."""
    url = "%s/%s/_apis/git/repositories/%s/items?path=%s&download=true&api-version=%s" % (
        org_url().rstrip("/"), _seg(a.project), _seg(a.wiki), quote(apath, safe="/"), API)
    return "[HTML view](%s)" % url


def cmd_wiki_attach(a, **kw):
    data = _read_file(a.file)
    path = _wiki_path(a)[:-len("/pages")] + "/attachments"
    q = {"name": a.name, "api-version": API}
    summary = {"name": a.name, "size": len(data)}
    if not a.yes:
        res = _write(a, "PUT", path, summary, query=q)
        res["link"] = _html_link(a, "/.attachments/" + a.name)
        return res
    _, _, body = request("PUT", path, query=q, body=base64.b64encode(data),
                         headers={"Content-Type": "application/octet-stream"}, **kw)
    apath = _json(body).get("path") or ""
    if not apath:
        raise AdoError("ADO did not return the attachment path")
    return {"path": apath, "link": _html_link(a, apath)}


def cmd_comment(a, **kw):
    if not _digits(a.id):
        raise AdoError("Work item id must be a number")
    text = _decode(_read_file(a.file))
    if not text.strip():
        raise AdoError("The comment file has no text")
    paras = "".join("<p>%s</p>" % html.escape(ln, quote=False)
                    for ln in text.splitlines() if ln.strip())
    path = "/%s/_apis/wit/workItems/%s/comments" % (_seg(a.project), a.id)
    res = _write(a, "POST", path, {"text": text},
                 query={"api-version": "7.1-preview.4"},
                 headers={"Content-Type": "application/json"},
                 body=_json_body({"text": paras}), **kw)
    if not a.yes:
        return res
    return {"id": _need_id(res, "comment")}


def cmd_create_test_case(a, **kw):
    raw = _read_file(a.file)
    try:
        patch = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise AdoError("The file is not valid JSON") from None
    if not isinstance(patch, list):
        raise AdoError("The file must hold a JSON Patch array")
    names = [str(op.get("path")) for op in patch if isinstance(op, dict)]
    res = _write(a, "POST", "/%s/_apis/wit/workitems/$Test%%20Case" % _seg(a.project),
                 {"fields": names}, query={"api-version": API},
                 headers={"Content-Type": "application/json-patch+json"}, body=raw, **kw)
    if not a.yes:
        return res
    return {"id": _need_id(res, "test case")}


def cmd_link(a, **kw):
    if not (_digits(a.id) and _digits(a.target)):
        raise AdoError("Work item ids must be numbers")
    patch = [{"op": "add", "path": "/relations/-",
              "value": {"rel": "Microsoft.VSTS.Common.TestedBy-Reverse",
                        "url": org_url() + "/_apis/wit/workItems/" + a.target}}]
    res = _write(a, "PATCH", "/%s/_apis/wit/workitems/%s" % (_seg(a.project), a.id),
                 {"fields": ["/relations/-"], "rel": "Microsoft.VSTS.Common.TestedBy-Reverse",
                  "target": a.target},
                 query={"api-version": API},
                 headers={"Content-Type": "application/json-patch+json"},
                 body=_json_body(patch), **kw)
    if not a.yes:
        return res
    return {"id": a.id, "target": a.target}


# ---------------------------------------------------------------------------
# Library: what workspace.py calls. Each function takes the same opener and
# token_source keywords as request(), so the tests can run without ADO.
# ---------------------------------------------------------------------------

MAX_PAGES = 200


def config():
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AdoError("ado-config.json is missing or is not valid JSON") from None
    if not isinstance(data, dict):
        raise AdoError("ado-config.json must hold one JSON object")
    return data


def get_json(path, query=None, **kw):
    q = dict(query or {})
    q.setdefault("api-version", API)
    _, _, body = request("GET", path, query=q, **kw)
    return _json(body)


def _items(data):
    if isinstance(data, list):
        return data
    return (data.get("value") or []) if isinstance(data, dict) else []


def get_paged(path, query=None, **kw):
    """Every item of a paged list. Follows the x-ms-continuationtoken header and
    stops at MAX_PAGES, or when ADO repeats a token."""
    items, token, seen = [], None, set()
    for _ in range(MAX_PAGES):
        q = dict(query or {})
        q.setdefault("api-version", API)
        if token:
            q["continuationToken"] = token
        _, headers, body = request("GET", path, query=q, **kw)
        items.extend(_items(_json(body)))
        token = headers.get("x-ms-continuationtoken")
        if not token or token in seen:
            break
        seen.add(token)
    return items


def send_json(method, path, obj, query=None, content_type="application/json", **kw):
    q = dict(query or {})
    q.setdefault("api-version", API)
    _, headers, body = request(method, path, query=q, headers={"Content-Type": content_type},
                               body=_json_body(obj), **kw)
    return _json(body), headers


def whoami(**kw):
    return cmd_whoami(None, **kw)["name"]


# Wiki

def _wiki(project, wiki):
    return "/%s/_apis/wiki/wikis/%s" % (_seg(project), _seg(wiki))


def wiki_tree(project, wiki, path, **kw):
    """The page at path with every page under it (no content)."""
    return get_json(_wiki(project, wiki) + "/pages", {"path": path, "recursionLevel": "full"}, **kw)


def wiki_page_by_id(project, wiki, page_id, **kw):
    return get_json(_wiki(project, wiki) + "/pages/%d" % int(page_id), **kw)


def wiki_read(project, wiki, path, content=True, **kw):
    """(content, version, page id) of a page, or (None, None, None) when it does not exist.
    With content=False only the version and the id are read."""
    q = {"path": path}
    if content:
        q["includeContent"] = "true"
    q["api-version"] = API
    try:
        _, headers, body = request("GET", _wiki(project, wiki) + "/pages", query=q, **kw)
    except AdoError as e:
        if e.status == 404:
            return None, None, None
        raise
    data = _json(body)
    return str(data.get("content") or ""), headers.get("etag"), data.get("id")


def wiki_write(project, wiki, path, content, version=None, **kw):
    """Create a page (no version) or update it (the version read just before). Returns the new
    version. ADO refuses a create over an existing page and an update over a newer version."""
    headers = {"Content-Type": "application/json"}
    if version:
        headers["If-Match"] = version
    try:
        _, rh, _ = request("PUT", _wiki(project, wiki) + "/pages", query={"path": path, "api-version": API},
                           headers=headers, body=_json_body({"content": content}), **kw)
    except AdoError as e:
        if e.status == 412 or (e.status == 409 and version):
            raise AdoError("The page changed on the wiki since it was read: " + path) from None
        raise
    etag = rh.get("etag")
    if not etag:
        raise AdoError("The page was saved but ADO returned no version: " + path)
    return etag


class AttachmentExists(AdoError):
    """The wiki already holds an attachment of this name."""


def wiki_attach(project, wiki, name, data, **kw):
    """Upload a wiki attachment. Returns its path, /.attachments/<name>."""
    try:
        _, _, body = request("PUT", _wiki(project, wiki) + "/attachments",
                             query={"name": name, "api-version": API}, body=base64.b64encode(data),
                             headers={"Content-Type": "application/octet-stream"}, **kw)
    except AdoError as e:
        text = str(e).lower()
        # The wiki answers a taken name with "... already exists", and not always with a 4xx status.
        if (e.status == 409 or "already exists" in text
                or (e.status and 400 <= e.status < 500 and "exist" in text)):
            raise AttachmentExists(str(e)) from None
        raise
    apath = _json(body).get("path") or ""
    if not apath:
        raise AdoError("ADO did not return the attachment path")
    return apath


def wiki_file(project, wiki, path, **kw):
    """The bytes of a file in the wiki's repository, by its path there."""
    repo = get_json(_wiki(project, wiki), **kw).get("repositoryId")
    if not repo:
        raise AdoError("ADO did not return the wiki's repository id")
    _, _, data = request("GET", "/%s/_apis/git/repositories/%s/items" % (_seg(project), _seg(repo)),
                         query={"path": path, "download": "true", "api-version": API},
                         headers={"Accept": "application/octet-stream"}, **kw)
    return data or b""


def wiki_attachment(project, wiki, name, **kw):
    """The bytes of a wiki attachment."""
    return wiki_file(project, wiki, "/.attachments/" + name, **kw)


# Work items

def work_item(wid, relations=False, **kw):
    q = {"$expand": "relations"} if relations else {}
    return get_json("/_apis/wit/workitems/%d" % int(wid), q, **kw)


def work_items(ids, **kw):
    ids = [str(int(i)) for i in ids]
    value = []
    for start in range(0, len(ids), 200):
        value.extend(_items(get_json("/_apis/wit/workitems", {"ids": ",".join(ids[start:start + 200])}, **kw)))
    return value


def add_comment(project, wid, html_text, **kw):
    data, _ = send_json("POST", "/%s/_apis/wit/workItems/%d/comments" % (_seg(project), int(wid)),
                        {"text": html_text}, query={"api-version": "7.1-preview.4"}, **kw)
    if data.get("id") is None:
        raise AdoError("ADO did not return the comment id: check the task before retrying")
    return data["id"]


def create_test_case(project, patch, **kw):
    data, _ = send_json("POST", "/%s/_apis/wit/workitems/$Test%%20Case" % _seg(project), patch,
                        content_type="application/json-patch+json", **kw)
    if data.get("id") is None:
        raise AdoError("ADO did not return the test case id: check ADO before retrying")
    return data["id"]


# Test plans and suites

def _tp(project):
    return "/%s/_apis/testplan" % _seg(project)


def suites_of_test_case(case_id, **kw):
    return _items(get_json("/_apis/testplan/suites", {"testCaseId": str(int(case_id))}, **kw))


def plans(project, **kw):
    return get_paged(_tp(project) + "/plans", **kw)


def plan(project, plan_id, **kw):
    return get_json(_tp(project) + "/plans/%d" % int(plan_id), **kw)


def plan_suites(project, plan_id, **kw):
    return get_paged(_tp(project) + "/Plans/%d/suites" % int(plan_id), **kw)


def create_plan(project, name, area, iteration, **kw):
    body = {"name": name}
    if area:
        body["areaPath"] = area
    if iteration:
        body["iteration"] = iteration
    data, _ = send_json("POST", _tp(project) + "/plans", body, **kw)
    return data


def create_requirement_suite(project, plan_id, root_suite_id, requirement_id, **kw):
    body = {"suiteType": "requirementTestSuite", "requirementId": int(requirement_id),
            "parentSuite": {"id": int(root_suite_id)}}
    data, _ = send_json("POST", _tp(project) + "/Plans/%d/suites" % int(plan_id), body, **kw)
    return data


def suite_entries(project, suite_id, **kw):
    return _items(get_json(_tp(project) + "/suiteentry/%d" % int(suite_id), **kw))


def suite_add_cases(project, plan_id, suite_id, case_ids, **kw):
    body = [{"workItem": {"id": int(i)}} for i in case_ids]
    data, _ = send_json("POST", _tp(project) + "/Plans/%d/Suites/%d/TestCase" % (int(plan_id), int(suite_id)),
                        body, **kw)
    return data


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise AdoError("Usage error: " + message)


def build_parser():
    p = _Parser(prog="ado.py", description="Azure DevOps REST client")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("whoami").set_defaults(fn=cmd_whoami)
    s = sub.add_parser("work-item")
    s.add_argument("id")
    s.add_argument("--relations", action="store_true")
    s.set_defaults(fn=cmd_work_item)
    s = sub.add_parser("work-items")
    s.add_argument("ids")
    s.set_defaults(fn=cmd_work_items)
    s = sub.add_parser("comments")
    s.add_argument("--project", required=True)
    s.add_argument("--id", required=True)
    s.add_argument("--top", default="50")
    s.set_defaults(fn=cmd_comments)
    for name, fn in (("wiki-pages", cmd_wiki_pages), ("wiki-page", cmd_wiki_page)):
        s = sub.add_parser(name)
        s.add_argument("--project", required=True)
        s.add_argument("--wiki", required=True)
        s.add_argument("--path", required=True)
        if name == "wiki-pages":
            s.add_argument("--one-level", action="store_true")
        else:
            s.add_argument("--out")
            s.add_argument("--replace", action="store_true")
        s.set_defaults(fn=fn)
    s = sub.add_parser("wiki-attachment")
    s.add_argument("--project", required=True)
    s.add_argument("--wiki", required=True)
    s.add_argument("--name", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--replace", action="store_true")
    s.set_defaults(fn=cmd_wiki_attachment)
    def writer(name, fn, *args):
        s = sub.add_parser(name)
        s.add_argument("--project", required=True)
        for arg in args:
            s.add_argument(arg, required=True)
        s.add_argument("--yes", action="store_true")
        s.set_defaults(fn=fn)
        return s

    s = writer("wiki-put", cmd_wiki_put, "--wiki", "--path", "--file")
    s.add_argument("--version")
    writer("wiki-attach", cmd_wiki_attach, "--wiki", "--file", "--name")
    writer("comment", cmd_comment, "--id", "--file")
    writer("create-test-case", cmd_create_test_case, "--file")
    s = writer("link", cmd_link, "--id", "--target")
    s.add_argument("--type", required=True, choices=["tests"])
    return p


def main(argv=None, opener=None, token_source=None, run=subprocess.run):
    # A piped stdout on Windows uses the console code page, which cannot encode
    # characters such as an arrow: print UTF-8 whatever the console is.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        args = build_parser().parse_args(argv)
    except AdoError as e:
        print(" ".join(str(e).split()), file=sys.stderr)
        return 1
    if token_source is None:
        def token_source():
            return get_token(run=run)
    try:
        result = args.fn(args, opener=opener, token_source=token_source)
    except AdoError as e:
        print(" ".join(str(e).split()), file=sys.stderr)
        return 1
    except Exception as e:  # no traceback: it could expose request details
        print("Unexpected error (%s)" % type(e).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
