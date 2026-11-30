from http.server import BaseHTTPRequestHandler
from http.cookies import SimpleCookie
import json
import mimetypes
import sys
from pathlib import Path
from urllib.parse import parse_qs,urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

from press import service

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.serve("GET")

    def do_POST(self):
        self.serve("POST")

    def serve(self,method):
        url = urlsplit(self.path)
        if url.path not in ("/api/index","/api/index.py"):
            if service.store.PROD or method!="GET":
                self.send_error(404)
                return
            root = ROOT / "public"
            file = (root/(url.path.lstrip("/") or "index.html")).resolve()
            if root not in file.parents or not file.is_file():
                self.send_error(404)
                return
            return self.reply(200,file.read_bytes(),mimetypes.guess_type(file)[0] or "application/octet-stream")
        data = {k:v[0] for k,v in parse_qs(url.query).items()}
        action = data.pop("action","")
        try:
            if service.store.PROD:
                service.require(len(service.SECRET)>=32 and not service.SECRET.startswith("local-only-"),
                                "Session configuration is pending.",503)
            if method=="POST":
                length = int(self.headers.get("Content-Length","0"))
                service.require(0<length<=3_900_000,"Request exceeds the upload limit.",413)
                raw = self.rfile.read(length)
                if action=="webhook":
                    return self.json_reply(200,service.webhook(raw,self.headers.get("Stripe-Signature","")))
                service.require(self.headers.get_content_type()=="application/json" and
                                self.headers.get("Sec-Fetch-Site")!="cross-site" and
                                self.headers.get("Origin",service.ORIGIN)==service.ORIGIN,
                                "Cross-origin request rejected.",403)
                data |= json.loads(raw)
            cookie = SimpleCookie(self.headers.get("Cookie","")).get("press_session")
            user = service.identity(cookie.value) if cookie else None
            result = service.dispatch(action,method,data,user)
            if isinstance(result,tuple):
                if len(result)==3:
                    mime,body,filename = result
                    if mime=="redirect":
                        self.send_response(303)
                        self.send_header("Location",body)
                        self.send_header("Cache-Control","no-store")
                        self.send_header("Content-Length","0")
                        self.end_headers()
                        return
                    return self.reply(200,body,mime,filename=filename)
                result,token = result
                return self.json_reply(200,result,token)
            return self.json_reply(200,result)
        except service.Fault as exc:
            return self.json_reply(exc.status,{"error":exc.message})
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,OverflowError) as exc:
            message = str(exc) if type(exc) is ValueError else "One or more fields are invalid."
            return self.json_reply(400,{"error":message[:400]})
        except Exception as exc:
            print("Pressline request failed",action,type(exc).__name__,flush=True)
            return self.json_reply(503,{"error":"The service is temporarily unavailable. Try again."})

    def json_reply(self,code,data,token=None):
        return self.reply(code,json.dumps(data).encode(),"application/json; charset=utf-8",token=token)

    def reply(self,code,data,mime,token=None,filename=None):
        self.send_response(code)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if filename:
            self.send_header("Content-Disposition",f'attachment; filename="{filename}"')
        if token is not None:
            secure = "; Secure" if service.store.PROD or service.ORIGIN.startswith("https:") else ""
            self.send_header("Set-Cookie",f"press_session={token}; HttpOnly; Path=/; SameSite=Lax; Max-Age={43200 if token else 0}{secure}")
        self.end_headers()
        self.wfile.write(data)
