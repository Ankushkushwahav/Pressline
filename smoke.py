"""Exercise the public endpoints from an isolated local server and database."""
import base64
import csv
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPCookieProcessor

import fitz
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
with socket.socket() as sock:
    sock.bind(("localhost",0))
    PORT = sock.getsockname()[1]
BASE = f"http://localhost:{PORT}"

def client():
    return build_opener(HTTPCookieProcessor(CookieJar()))

def call(browser, action, data=None, status=200, **params):
    url = BASE+"/api/index?"+urlencode({"action":action,**params})
    body = None if data is None else json.dumps(data).encode()
    try:
        with browser.open(Request(url,data=body,headers={"Content-Type":"application/json"}),timeout=12) as response:
            assert response.status==status,(action,response.status,status)
            return json.load(response) if "json" in response.headers["Content-Type"] else response.read()
    except HTTPError as exc:
        assert exc.code==status,(action,exc.code,status,exc.read())

def check():
    visitor,customer,other,admin = (client() for _ in range(4))
    products=call(visitor,"catalog")["products"]
    assert len(products)==6
    for product in products:
        with visitor.open(BASE+"/work/"+product["id"]+".webp") as image:
            assert image.status==200
    login = lambda browser,email,password: call(browser,"login",dict(email=email,password=password))
    login(customer,"customer@example.test","LocalPrint2026!")
    login(admin,"admin@example.test","LocalAdmin2026!")
    call(other,"signup",dict(email="other@example.test",name="Other",password="OtherSecret2026!"))
    assert call(other,"profile",dict(name="Updated",company="Club"))["company"]=="Club"
    p=next(p for p in products if p["id"]=="race")
    layer=dict(type="text",text="{{number}} · {{name}}",color="#202c27",font="Bold",
               min=1,max=20,tracking=0.2,x=5,y=25,w=90,h=50,angle=0)
    data=dict(product=p["id"],background="#f2eee2",layers=[layer],csv="number,name\n204,Ari\n205,Sam",
              config=dict(width=180,height=120,quantity=100,material="Tyvek",orientation="landscape"))
    assert call(visitor,"preview",data).startswith(b"\x89PNG")
    call(visitor,"create",data,status=401)
    call(customer,"create",data|{"layers":[layer|{"x":65}]},status=400)
    call(customer,"create",data|{"csv":"number,name\n204"},status=400)
    o=call(customer,"create",data)
    assert o["price"]["discount"]==12 and o["price"]["total"]==o["price"]["vat"]+o["price"]["net"]
    id=o["id"]
    call(customer,"pay",{"id":id})
    call(admin,"production",status=409,id=id)
    call(customer,"production",status=403,id=id)
    call(other,"proof",status=404,id=id,version=1)
    call(other,"users",status=403)
    call(customer,"request",dict(id=id,note="Rotate the text"))
    call(customer,"approve",dict(id=id,version=1),status=400)
    revised=call(admin,"revision",data|{"id":id,"layers":[layer|{"angle":15}]})
    assert len(revised["proofs"])==2
    call(customer,"approve",dict(id=id,version=1),status=400)
    assert call(customer,"approve",dict(id=id,version=2))["approved"]["actor"]=="customer@example.test"
    assert call(customer,"proof",id=id,version=1,row=2)!=call(customer,"proof",id=id,version=2,row=2)
    assert call(customer,"invoice",id=id).startswith(b"%PDF")
    with zipfile.ZipFile(io.BytesIO(call(admin,"production",id=id))) as bundle:
        assert len(bundle.namelist())==4 and all(name.startswith(id+"_race_") for name in bundle.namelist())
        files=[bundle.read(name) for name in bundle.namelist() if name.endswith(".png")]
        assert files[0]!=files[1]
        assert 299<Image.open(io.BytesIO(files[0])).info["dpi"][0]<301
        with fitz.open(stream=bundle.read(next(n for n in bundle.namelist() if n.endswith(".pdf"))),filetype="pdf") as pdf:
            assert round(pdf[0].trimbox.width*25.4/72)==180
            assert round(pdf[0].bleedbox.width*25.4/72)==186
    for stage in ("Artwork","Proof","Production","Completed"):
        assert call(admin,"advance",dict(id=id,stage=stage))["stage"]==stage
    order=call(customer,"reorder",dict(id=id))
    assert order["stage"]=="Quote" and order["proofs"][0]["row_count"]==2
    assert len(call(customer,"orders"))==2 and call(other,"orders")==[]
    rows=list(csv.DictReader(io.StringIO(call(admin,"accounting").decode())))
    assert rows[0]["InvoiceNumber"]==id
    call(admin,"user",dict(email="other@example.test",enabled=False))
    assert call(other,"me") is None
    change={k:p[k] for k in ("id","base","setup","area","bleed","template")}
    assert call(admin,"product",change|{"setup":2000})["setup"]==2000
    for name,mime,content in [
        ("simple.svg","image/svg+xml",b'<svg xmlns="http://www.w3.org/2000/svg" width="30" height="15"><rect width="30" height="15" fill="red"/></svg>'),
        ("race.ai","application/pdf",call(customer,"invoice",id=id)),
        ("race.pdf","application/pdf",call(customer,"invoice",id=id)),
        ("race.png","image/png",files[0])]:
        artwork=dict(type="image",x=0,y=0,w=100,h=100,angle=0,
                     upload=dict(name=name,data=base64.b64encode(content).decode()))
        assert call(visitor,"preview",data|{"layers":[artwork],"csv":""}).startswith(b"\x89PNG"),mime

    # Signed event processing is exercised without contacting Stripe.
    event=dict(type="checkout.session.completed",data={"object":dict(
        payment_status="paid",metadata={"order_id":order["id"]},
        amount_total=order["price"]["total"],currency="gbp",
        client_reference_id=order["id"],payment_intent="pi_test")})
    stamp=str(int(time.time()))
    raw=json.dumps(event).encode()
    signature=hmac.new(b"local-smoke-hook",stamp.encode()+b"."+raw,"sha256").hexdigest()
    webhook=BASE+"/api/index?action=webhook"
    for _ in range(2):
        with visitor.open(Request(webhook,data=raw,headers={"Stripe-Signature":f"t={stamp},v1={signature}"})) as response:
            assert response.status==200
    updated=next(x for x in call(admin,"orders") if x["id"]==order["id"])
    assert [e["label"] for e in updated["events"]].count("Payment received")==1
    print("PASS: catalogue, authentication, isolation, artwork formats, pricing, CSV, proof history, approval, production, reorder, receipts, admin, accounting and webhook replay.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as directory:
        env={k:v for k,v in os.environ.items() if k not in {"VERCEL","SUPABASE_URL","SUPABASE_SECRET_KEY","RESEND_API_KEY"}}
        env.update(DEMO_MODE="1",PORT=str(PORT),APP_ORIGIN=BASE,SQLITE_PATH=str(Path(directory)/"db.sqlite"),
                   STRIPE_WEBHOOK_SECRET="local-smoke-hook")
        with (Path(directory)/"server.log").open("w+") as log:
            process=subprocess.Popen([sys.executable,"run.py"],cwd=ROOT,env=env,stdout=log,stderr=log)
            try:
                for _ in range(50):
                    try:
                        client().open(BASE,timeout=.5).close()
                        break
                    except URLError:
                        time.sleep(.08)
                check()
            except Exception:
                log.seek(0)
                print(log.read())
                raise
            finally:
                process.terminate()
                process.wait(timeout=5)
