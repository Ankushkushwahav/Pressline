"""Service-only PostgREST persistence, with a SQLite adapter for local review."""
import json
import os
import sqlite3
from urllib import request, error

URL = os.getenv("SUPABASE_URL", "").rstrip("/")
KEY = os.getenv("SUPABASE_SECRET_KEY", "")
PROD = bool(os.getenv("VERCEL"))
PATH = os.getenv("SQLITE_PATH", "pressline.sqlite")

def remote(path, method="GET", data=None, headers=None):
    req = request.Request(path, data=data, method=method, headers=headers or {})
    with request.urlopen(req, timeout=15) as response:
        return json.load(response)

def db():
    connection = sqlite3.connect(PATH, timeout=10)
    connection.execute("CREATE TABLE IF NOT EXISTS records (kind TEXT, id TEXT, rev INTEGER, body TEXT, PRIMARY KEY(kind,id))")
    return connection

def query(kind, id=None, owner=None):
    if URL and KEY:
        from urllib.parse import quote
        path = f"{URL}/rest/v1/press_records?kind=eq.{quote(kind)}"
        if id is not None:
            path += "&id=eq." + quote(id, safe="")
        if owner is not None:
            path += "&body->>owner=eq." + quote(owner, safe="")
        headers = {"apikey": KEY}
        if id is not None:
            return remote(path,headers=headers)
        results = []
        while True:
            page = remote(path+f"&order=id.asc&limit=200&offset={len(results)}",headers=headers)
            results.extend(page)
            if len(page)<200:
                return results
    if PROD:
        raise RuntimeError("Supabase configuration is required")
    with db() as conn:
        rows = conn.execute("SELECT id,rev,body FROM records WHERE kind=? AND (? IS NULL OR id=?)"
                            " AND (? IS NULL OR json_extract(body,'$.owner')=?)",
                            (kind,id,id,owner,owner)).fetchall()
    return [{"id": i,"rev": r,"body": json.loads(b)} for i,r,b in rows]

def get(kind, id):
    return next(iter(query(kind, id)), None)

def put(kind, id, body, rev=None):
    """A missing revision inserts. Existing records update by compare-and-swap."""
    value = {"kind":kind,"id":id,"rev": 1 if rev is None else rev+1,"body":body}
    if URL and KEY:
        try:
            return bool(remote(f"{URL}/rest/v1/rpc/press_write", "POST",
                               json.dumps({"record":value,"expected":rev}).encode(),
                               {"apikey":KEY,"Content-Type":"application/json"}))
        except error.HTTPError as exc:
            if exc.code == 409:
                return False
            raise
    if PROD:
        raise RuntimeError("Supabase configuration is required")
    with db() as conn:
        if rev is None:
            result = conn.execute("INSERT OR IGNORE INTO records VALUES (?, ?, 1, ?)",
                                  (kind,id,json.dumps(body)))
        else:
            result = conn.execute("UPDATE records SET rev=rev+1,body=? WHERE kind=? AND id=? AND rev=?",
                                  (json.dumps(body),kind,id,rev))
        return result.rowcount == 1


def production_link(key, content=None):
    """Return a short-lived link to a private production archive, if present."""
    from urllib.parse import quote
    storage = URL+"/storage/v1"
    path = "/press-production/"+quote(key,safe="/")
    headers = {"apikey":KEY}
    if content is not None:
        remote(storage+"/object"+path,"POST",content,
               headers|{"Content-Type":"application/zip","x-upsert":"true"})
    try:
        result = remote(storage+"/object/sign"+path,"POST",b'{"expiresIn":60}',
                        headers|{"Content-Type":"application/json"})
    except error.HTTPError as exc:
        if content is None and exc.code in (400,404):
            return None
        raise
    relative = result["signedURL"]
    if not relative.startswith("/object/sign/press-production/"):
        raise RuntimeError("Unexpected storage link")
    return storage+relative+"&download="
