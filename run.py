import os
from http.server import ThreadingHTTPServer

# Demo payment is opt-in for local evaluation. The Vercel runtime always disables it.
from api.index import handler
from press import service

if __name__ == "__main__":
    if service.DEMO:
        for email,name,pw,role in [
            ("customer@example.test","Taylor Morgan","LocalPrint2026!","customer"),
            ("admin@example.test","Studio Operator","LocalAdmin2026!","admin")]:
            if not service.store.get("user",email):
                service.register(dict(email=email,name=name,password=pw),role)
    port = int(os.getenv("PORT","8000"))
    print(f"Pressline listening on http://localhost:{port}",flush=True)
    ThreadingHTTPServer(("0.0.0.0",port),handler).serve_forever()
