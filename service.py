import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlencode

from . import art, catalog, store

STAGES = ["Quote","Order","Artwork","Proof","Production","Completed"]
DEMO = os.getenv("DEMO_MODE") == "1" and not store.PROD
SECRET = os.getenv("SESSION_SECRET", "local-only-"+secrets.token_hex(32))
STRIPE = os.getenv("STRIPE_SECRET_KEY","")
HOOK = os.getenv("STRIPE_WEBHOOK_SECRET","")
RESEND = os.getenv("RESEND_API_KEY","")
ORIGIN = os.getenv("APP_ORIGIN","http://localhost:8000").rstrip("/")
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+$")
ACCOUNT = ("customer","admin")

class Fault(Exception):
    def __init__(self,status,message):
        self.status,self.message = status,message

def require(ok, message, status=400):
    if not ok:
        raise Fault(status,message)

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def digest(password,salt):
    return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()

def token(email):
    payload = base64.urlsafe_b64encode(json.dumps([email,int(time.time())+43200]).encode()).decode()
    return payload+"."+hmac.new(SECRET.encode(),payload.encode(),"sha256").hexdigest()

def identity(cookie):
    try:
        raw,signature = cookie.split(".")
        if not hmac.compare_digest(signature,hmac.new(SECRET.encode(),raw.encode(),"sha256").hexdigest()):
            return None
        email, expires = json.loads(base64.urlsafe_b64decode(raw))
        if expires>time.time():
            return store.get("user",email)
    except (TypeError,ValueError):
        pass
    return None

def user_view(user):
    body = user["body"]
    return {k:body[k] for k in ("email","name","role","enabled","company")}

def register(data,role="customer"):
    email = data.get("email","").strip().lower()
    password = data.get("password","")
    name = data.get("name","").strip()
    require(len(email)<=160 and EMAIL.fullmatch(email) and 12<=len(password)<=128 and 1<=len(name)<=80,
            "Enter a name, a valid email and a password of 12–128 characters.")
    salt = secrets.token_hex(16)
    user = dict(email=email,name=name,company="",enabled=True,role=role,salt=salt,hash=digest(password,salt))
    require(store.put("user",email,user),"An account already uses this email.",409)
    return {"id":email,"body":user}

def signin(data):
    email = data.get("email","").strip().lower()
    password = data.get("password","")
    require(len(email)<=160 and len(password)<=128,"Invalid credentials.",401)
    user = store.get("user",email)
    salt = user["body"]["salt"] if user else "0"*32
    match = hmac.compare_digest(digest(password,salt),user["body"]["hash"] if user else "0"*128)
    require(user and match and user["body"]["enabled"],"Invalid credentials or disabled account.",401)
    return user

def notify(order, event):
    if not RESEND or not os.getenv("EMAIL_FROM"):
        return
    payload = dict(to=[order["owner"]],**{"from":os.environ["EMAIL_FROM"]},
                   subject=f"Pressline {order['id']} · {event}",
                   text=f"Job {order['id']} for {order['product']['name']}: {event}.\nOpen your dashboard: {ORIGIN}/#account")
    try:
        store.remote("https://api.resend.com/emails","POST",json.dumps(payload).encode(),
                     {"Authorization":"Bearer "+RESEND,"Content-Type":"application/json",
                      "Idempotency-Key":order["id"]+"/"+str(len(order["events"]))})
    except Exception as exc:
        print("Email delivery error", order["id"], type(exc).__name__)

def event(order,label,actor):
    order["events"].append(dict(label=label,actor=actor,date=now()))

def order_view(order):
    safe = dict(order)
    safe["proofs"] = [dict(version=p["version"],date=p["date"],row_count=p["row_count"],
                           batch_size=batch_size(order,p)) for p in order["proofs"]]
    safe.pop("session",None)
    safe.pop("payment_attempt",None)
    return safe

def batch_size(order,proof):
    large = order["config"]["width"]*order["config"]["height"]>40_000
    uploaded = any(layer["type"]=="image" for layer in proof["design"]["layers"])
    return 1 if large or uploaded else 4

def checkout_session(row):
    order = row["body"]
    require(STRIPE and HOOK,"Payment gateway configuration is pending.",503)
    headers = {"Authorization":"Bearer "+STRIPE}
    attempts = order.get("payment_attempt",0)
    if order.get("session"):
        prior = store.remote("https://api.stripe.com/v1/checkout/sessions/"+order["session"],headers=headers)
        if prior["status"]=="open":
            return prior
        require(prior["status"]=="expired","Payment is processing. Refresh your dashboard shortly.",409)
    params = {"mode":"payment","success_url":ORIGIN+"/?paid=1#account","cancel_url":ORIGIN+"/#account",
              "customer_email":order["owner"],"client_reference_id":order["id"],
              "metadata[order_id]":order["id"],"shipping_address_collection[allowed_countries][0]":"GB",
              "line_items[0][price_data][currency]":"gbp",
              "line_items[0][price_data][product_data][name]":order["product"]["name"]+" · "+order["id"],
              "line_items[0][price_data][unit_amount]":order["price"]["total"],"line_items[0][quantity]":1}
    session = store.remote("https://api.stripe.com/v1/checkout/sessions","POST",urlencode(params).encode(),
                           headers|{"Content-Type":"application/x-www-form-urlencoded",
                                    "Idempotency-Key":order["id"]+"-"+str(attempts)})
    order.update(session=session["id"],payment_attempt=attempts+1)
    require(store.put("order",order["id"],order,row["rev"]),"The job changed. Try checkout again.",409)
    return session

def webhook(raw,signature):
    require(bool(HOOK),"Webhook unavailable.",503)
    fields = [p.split("=",1) for p in signature.split(",") if "=" in p]
    stamp = next((v for k,v in fields if k=="t"),"")
    require(stamp.isdecimal() and abs(time.time()-int(stamp))<=300,"Invalid webhook timestamp.",400)
    expected = hmac.new(HOOK.encode(),stamp.encode()+b"."+raw,"sha256").hexdigest()
    require(any(k=="v1" and hmac.compare_digest(v,expected) for k,v in fields),"Invalid webhook signature.",400)
    payload = json.loads(raw)
    if payload["type"] not in ("checkout.session.completed","checkout.session.async_payment_succeeded"):
        return {"ok":True}
    session = payload["data"]["object"]
    if session["payment_status"]!="paid":
        return {"ok":True}
    row = store.get("order",session["metadata"]["order_id"])
    require(row,"Order missing.",404)
    order = row["body"]
    require(session["amount_total"]==order["price"]["total"] and session["currency"]=="gbp" and session["client_reference_id"]==order["id"],
            "Payment amount or reference mismatch.",409)
    require(DEMO or session["id"]==order.get("session"),"Checkout reference mismatch.",409)
    if not order["paid"]:
        shipping = (session.get("collected_information") or {}).get("shipping_details") or session.get("shipping_details")
        order.update(paid=now(),stage="Order",payment_ref=session["payment_intent"],shipping=shipping)
        event(order,"Payment received","Stripe")
        require(store.put("order",order["id"],order,row["rev"]),"Concurrent update. Retry.",409)
        notify(order,"Payment received")
    return {"ok":True}

def create_order(email,product,config,price,proof=None):
    id = "PL-"+secrets.token_hex(5).upper()
    order = dict(id=id,owner=email,product=product,config=config,price=price,date=now(),
                 stage="Quote",paid=None,proofs=[],approved=None,request=None,events=[])
    if proof:
        order["proofs"] = [proof|dict(version=1,date=now())]
    event(order,"Quote created",email)
    require(store.put("order",id,order),"Please retry creating the order.",409)
    return order_view(order)

def change_order(action,row,user,data):
    order = row["body"]
    actor = user["body"]["email"]
    admin = user["body"]["role"]=="admin"
    label = None
    if action=="pay":
        require(not admin and not order["paid"] and order["proofs"],"A saved proof is required before checkout.")
        if not DEMO:
            session = checkout_session(row)
            return {"url":session["url"]}
        order.update(paid=now(),payment_ref="local-demo",stage="Order")
        label = "Demo payment recorded"
    elif action=="revision":
        require(not order["approved"] and (not admin or order["request"]),"Only an open revision can be edited.")
        require(not order["proofs"] or order["request"],"Request a revision before replacing this proof.")
        require(len(order["proofs"])<8,"The proof revision limit has been reached.")
        design,rows = art.design_payload(data,order["config"])
        art.check_design(order["product"],order["config"],design,rows)
        version = len(order["proofs"])+1
        order["proofs"].append(dict(version=version,design=design,date=now(),row_count=len(rows)))
        order["request"] = None
        label = f"Proof v{version} available"
    elif action=="request":
        note = data["note"].strip()
        require(not admin and order["proofs"] and not order["approved"] and not order["request"] and 1<=len(note)<=500,
                "Enter a revision request of up to 500 characters.")
        order["request"] = note
        label = "Proof changes requested · "+note
    elif action=="approve":
        require(not admin and not order["approved"] and not order["request"] and len(order["proofs"])==data["version"]>0,
                "Only the current proof can be approved.")
        order["approved"] = dict(version=data["version"],actor=actor,date=now())
        label = "Proof v"+str(data["version"])+" approved"
    elif action=="advance":
        require(admin,"Administrator access required.",403)
        stage = STAGES.index(order["stage"])
        require(0<stage<len(STAGES)-1 and order["paid"],"The pipeline needs a paid, open order.")
        require(STAGES[stage+1]!="Production" or order["approved"],"Production requires an approved proof.")
        require(STAGES[stage+1]==data["stage"],"Choose the next pipeline stage.")
        order["stage"] = data["stage"]
        label = "Stage updated to "+data["stage"]
    event(order,label,actor)
    require(store.put("order",order["id"],order,row["rev"]),"The job changed. Reload and try again.",409)
    notify(order,label)
    return order_view(order)

def dispatch(action,method,data,user):
    if action=="catalog" and method=="GET":
        return {"products":catalog.catalogue(),"demo":DEMO}
    if action in ("login","signup") and method=="POST":
        person = signin(data) if action=="login" else register(data)
        return user_view(person),token(person["id"])
    if action=="logout" and method=="POST":
        return {"ok":True},""
    if action=="me" and method=="GET":
        return user_view(user) if user and user["body"]["enabled"] else None
    if action=="preview" and method=="POST":
        product = select_product(data["product"])
        config,_ = catalog.quote(product,data["config"])
        design,rows = art.design_payload(data,config)
        index = art.number(data.get("row",1),1,len(rows) or 1)
        return ("image/png",art.proof_png(product,config,design,rows[index-1] if rows else None),None)
    require(user and user["body"]["enabled"],"Sign in to continue.",401)
    actor = user["id"]
    admin = user["body"]["role"]=="admin"
    if action=="profile" and method=="POST":
        name,company = data["name"].strip(),data["company"].strip()
        require(1<=len(name)<=80 and len(company)<=100,"Enter a name and company within the field limits.")
        user["body"].update(name=name,company=company)
        require(store.put("user",actor,user["body"],user["rev"]),"Profile changed. Please retry.",409)
        return user_view(user)
    if action=="orders" and method=="GET":
        rows = store.query("order",owner=None if admin else actor)
        return [order_view(row["body"]) for row in sorted(rows,key=lambda r:r["body"]["date"],reverse=True)]
    if action=="users" and method=="GET":
        require(admin,"Administrator access required.",403)
        return [user_view(row) for row in store.query("user")]
    if action=="user" and method=="POST":
        require(admin,"Administrator access required.",403)
        target = store.get("user",data["email"])
        require(target and target["body"]["role"]=="customer" and type(data["enabled"]) is bool,"Only customer accounts can be managed here.")
        target["body"]["enabled"] = data["enabled"]
        require(store.put("user",target["id"],target["body"],target["rev"]),"Account changed. Please retry.",409)
        return user_view(target)
    if action=="product" and method=="POST":
        require(admin,"Administrator access required.",403)
        product = select_product(data["id"])
        for k,lo,hi in [("base",1,100000),("setup",0,100000),("area",0,100),("bleed",0,5)]:
            product[k] = int(art.number(data[k],lo,hi))
        template = data["template"]
        require(1<=len(template["text"])<=80 and art.COLOR.fullmatch(template["color"]) and art.COLOR.fullmatch(template["background"]),
                "Enter valid template text and colours.")
        product["template"] = {k:template[k] for k in ("text","color","background")}
        old = store.get("catalog",product["id"])
        require(store.put("catalog",product["id"],product,old["rev"] if old else None),"Product changed. Please retry.",409)
        return product
    if action=="create" and method=="POST":
        require(not admin,"Use a customer account to order.",403)
        product = select_product(data["product"])
        config,price = catalog.quote(product,data["config"])
        design,rows = art.design_payload(data,config)
        art.check_design(product,config,design,rows)
        return create_order(actor,product,config,price,dict(design=design,row_count=len(rows)))
    if action=="accounting" and method=="GET":
        require(admin,"Administrator access required.",403)
        return accounting([r["body"] for r in store.query("order") if r["body"]["paid"]])
    row = store.get("order",data.get("id",""))
    require(row and (admin or row["body"]["owner"]==actor),"Job not found.",404)
    order = row["body"]
    if action=="reorder" and method=="POST":
        require(not admin and order["approved"],"Only approved jobs can be reordered.")
        product = select_product(order["product"]["id"])
        config,price = catalog.quote(product,order["config"])
        return create_order(actor,product,config,price,order["proofs"][order["approved"]["version"]-1])
    if method=="POST" and action in ("pay","revision","request","approve","advance"):
        return change_order(action,row,user,data)
    if action=="design" and method=="GET":
        require(order["proofs"],"Proof missing.",404)
        return order["proofs"][-1]["design"]
    if action=="proof" and method=="GET":
        version = int(data["version"])
        require(1<=version<=len(order["proofs"]),"Proof version missing.",404)
        design,rows = art.design_payload(order["proofs"][version-1]["design"],order["config"])
        index = int(data.get("row",1))
        require(1<=index<=(len(rows) or 1),"Proof row missing.",404)
        return "image/png",art.proof_png(order["product"],order["config"],design,rows[index-1] if rows else None),None
    if action=="production" and method=="GET":
        require(admin,"Administrator access required.",403)
        require(order["approved"] and order["paid"],"Paid order and proof approval required.",409)
        start = int(data.get("start",1))
        approved = order["proofs"][order["approved"]["version"]-1]
        count = batch_size(order,approved)
        require(1<=start<=(approved["row_count"] or 1) and (start-1)%count==0,"Production batch missing.",404)
        if store.URL and store.KEY:
            prefix = f"{order['id']}_{order['product']['id']}_{order['date'][:10]}_Output"
            key = f"{prefix}/v{approved['version']}/{prefix}_{start:03d}.zip"
            link = store.production_link(key)
            if not link:
                _,archive = art.production(order,start,count)
                link = store.production_link(key,archive)
            return ("redirect",link,None)
        prefix,archive = art.production(order,start,count)
        return "application/zip",archive,prefix+".zip"
    if action=="invoice" and method=="GET":
        require(order["paid"],"Receipts become available after payment.",409)
        return "application/pdf",receipt(order),order["id"]+"_receipt.pdf"
    raise Fault(404,"Unknown operation.")

def select_product(id):
    product = next((p for p in catalog.catalogue() if p["id"]==id),None)
    require(product,"Product not found.",404)
    return product

def receipt(order):
    import fitz
    price = order["price"]
    with fitz.open() as doc:
        page = doc.new_page()
        lines = ["PRESSLINE / PAYMENT RECEIPT",order["id"],order["owner"],"Paid "+order["paid"],
                 order["product"]["name"],"Quantity "+str(order["config"]["quantity"]),
                 *[f"{label}: GBP {price[key]/100:.2f}" for key,label in [("net","Net"),("vat","VAT"),("total","Total")]]]
        for index,line in enumerate(lines):
            page.insert_text((55,75+30*index),line,fontsize=14)
        return doc.tobytes()

def accounting(orders):
    import csv,io
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["ContactName","EmailAddress","InvoiceNumber","InvoiceDate","DueDate","Description","Quantity","UnitAmount","AccountCode","TaxType","Currency"])
    for x in orders:
        email = "'"+x["owner"] if x["owner"].startswith(("=","+","-","@")) else x["owner"]
        writer.writerow([email,email,x["id"],x["paid"][:10],x["paid"][:10],x["product"]["name"],1,
                         f"{x['price']['net']/100:.2f}","200","OUTPUT2","GBP"])
    return "text/csv; charset=utf-8",buffer.getvalue().encode(),"pressline-xero.csv"
