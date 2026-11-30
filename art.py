"""Shared renderer for proofs and production. Physical dimensions are in millimetres."""
import base64
import csv
import io
import re
import warnings
import zipfile
from xml.etree import ElementTree

import fitz
from PIL import Image, ImageColor, ImageDraw, ImageFont

from pathlib import Path
FONTS = {label: str(Path(__file__).with_name(file)) for label,file in [
    ("Sans","DejaVuSans.ttf"),("Bold","DejaVuSans-Bold.ttf"),("Serif","DejaVuSerif.ttf")]}
COLOR = re.compile(r"#[a-fA-F0-9]{6}$")
TOKEN = re.compile(r"\{\{([\w -]+)\}\}")
Image.MAX_IMAGE_PIXELS = 16_000_000

def number(value, low, high):
    if type(value) not in (int,float) or not low<=value<=high:
        raise ValueError(f"Use a number between {low} and {high}.")
    return value

def raster_upload(upload, width, height):
    try:
        name = upload["name"].lower().rsplit(".",1)[-1]
        data = base64.b64decode(upload["data"],validate=True)
        if len(data)>2_000_000:
            raise ValueError()
        if name=="png":
            with warnings.catch_warnings():
                warnings.simplefilter("error",Image.DecompressionBombWarning)
                image = Image.open(io.BytesIO(data),formats=["PNG"]).convert("RGBA")
        elif name in ("svg","pdf","ai"):
            if name=="svg":
                if re.search(rb'<!|\burl\s*\(',data,re.I):
                    raise ValueError()
                for node in ElementTree.fromstring(data).iter():
                    if node.tag.rsplit("}",1)[-1] in ("script","style","foreignObject","image"):
                        raise ValueError()
                    if any(key.endswith("href") and not val.startswith("#") for key,val in node.attrib.items()):
                        raise ValueError()
            with fitz.open(stream=data,filetype="svg" if name=="svg" else "pdf") as doc:
                if doc.page_count!=1 or doc.needs_pass:
                    raise ValueError()
                page = doc[0]
                scale = min(width/page.rect.width,height/page.rect.height)
                pix = page.get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=True)
                image = Image.frombytes("RGBA",(pix.width,pix.height),pix.samples)
        else:
            raise ValueError()
        image.thumbnail((width,height),Image.Resampling.LANCZOS)
        return image
    except Exception as exc:
        raise ValueError("Upload a valid PNG, self-contained SVG, single-page PDF or PDF-compatible AI (up to 2 MB).") from exc

def design_payload(data, config):
    bg = data.get("background")
    if not isinstance(bg,str) or not COLOR.fullmatch(bg):
        raise ValueError("Choose a valid background colour.")
    layers = data.get("layers",[])
    if not isinstance(layers,list) or len(layers)>12:
        raise ValueError("Use up to 12 artwork layers.")
    clean = []
    for layer in layers:
        box = {k:number(layer[k],lo,hi) for k,lo,hi in [
            ("x",0,100),("y",0,100),("w",1,100),("h",1,100),("angle",-180,180)]}
        if box["x"]+box["w"]>100.001 or box["y"]+box["h"]>100.001:
            raise ValueError("Keep each layer inside the print area.")
        if layer["type"]=="text":
            if layer["font"] not in FONTS or not COLOR.fullmatch(layer["color"]) or not isinstance(layer["text"],str) or not 1<=len(layer["text"])<=100 or any(ord(c)<32 for c in layer["text"]):
                raise ValueError("Use a supported font, colour and single line of up to 100 characters.")
            minimum = number(layer["min"],0.8,30)
            maximum = number(layer["max"],minimum,45)
            layer = dict(type="text",text=layer["text"],font=layer["font"],color=layer["color"],
                         min=minimum,max=maximum,tracking=number(layer["tracking"],-0.3,3))
        elif layer["type"]=="image":
            upload = layer["upload"]
            layer = dict(type="image",upload=dict(name=upload["name"][:120],data=upload["data"]))
        else:
            raise ValueError("Unsupported artwork layer.")
        clean.append(box|layer)
    raw = data.get("csv","")
    if not isinstance(raw,str) or len(raw)>24000:
        raise ValueError("CSV is too large.")
    reader = csv.DictReader(io.StringIO(raw),strict=True)
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ValueError("CSV contains invalid quoting.") from exc
    fields = reader.fieldnames or []
    tokens = {token for l in clean if l["type"]=="text" for token in TOKEN.findall(l["text"])}
    if len(rows)>25 or len(rows)>config["quantity"] or len(fields)!=len(set(fields)) or any(not re.fullmatch(r"[\w -]{1,40}",f) for f in fields):
        raise ValueError("Use unique CSV headers and at most 25 rows within the order quantity.")
    if any(None in row or any(val is None or len(val)>100 or any(ord(c)<32 for c in val) for val in row.values()) for row in rows):
        raise ValueError("Each CSV row must match the header and use single-line values of up to 100 characters.")
    if (tokens and not rows) or tokens-set(fields):
        raise ValueError("Every {{placeholder}} needs a matching CSV column and at least one data row.")
    return dict(background=bg,layers=clean,csv=raw), rows

def pixels(mm,dpi):
    return round(mm*dpi/25.4)

def render(config, product, design, row=None, dpi=None, cache=None):
    dpi = dpi or product["dpi"]
    cache = {} if cache is None else cache
    bleed = product["bleed"]
    w,h = (pixels(config[key],dpi) for key in ("width","height"))
    margin = pixels(bleed,dpi)
    art = Image.new("RGBA",(w+2*margin,h+2*margin),design["background"])
    for layer in design["layers"]:
        bw,bh = (max(1, round(ref*layer[key]/100)) for key,ref in [("w",w),("h",h)])
        angle = layer["angle"]
        # Fit inside the box even after rotation by shrinking the available canvas.
        import math
        sin,cos = abs(math.sin(math.radians(angle))),abs(math.cos(math.radians(angle)))
        factor = min(1, bw/(cos*bw+sin*bh), bh/(sin*bw+cos*bh))
        iw,ih = max(1,int(bw*factor)),max(1,int(bh*factor))
        if layer["type"]=="image":
            upload = layer["upload"]
            key = (upload["name"],upload["data"],iw,ih)
            if key not in cache:
                cache[key] = raster_upload(upload,iw,ih)
            img = cache[key]
        else:
            value = TOKEN.sub(lambda m:(row or {}).get(m[1],m[0]),layer["text"])
            if not value.strip():
                continue
            tracking = round(layer["tracking"]*dpi/25.4)
            minimum = max(1,pixels(layer["min"],dpi))
            maximum = max(minimum,pixels(layer["max"],dpi))
            for size in range(maximum,minimum-1,-1):
                font = ImageFont.truetype(FONTS[layer["font"]],size)
                positions = []
                x = 0
                for char in value:
                    positions.append(x)
                    x += max(1,font.getlength(char)+tracking)
                boxes = [font.getbbox(char) for char in value]
                left = min(x+b[0] for x,b in zip(positions,boxes))
                right = max(x+b[2] for x,b in zip(positions,boxes))
                top,bottom = min(b[1] for b in boxes),max(b[3] for b in boxes)
                if right-left<=iw and bottom-top<=ih:
                    break
            else:
                raise ValueError("Text cannot fit at its minimum size. Widen the layer, shorten the text or lower the minimum.")
            img = Image.new("RGBA",(max(1,math.ceil(right-left)),max(1,bottom-top)))
            draw = ImageDraw.Draw(img)
            for x,char in zip(positions,value):
                draw.text((x-left,-top),char,fill=layer["color"],font=font)
        if angle:
            img = img.rotate(-angle,expand=True,resample=Image.Resampling.BICUBIC)
        if img.width>bw or img.height>bh:
            img.thumbnail((bw,bh),Image.Resampling.LANCZOS)
        x = margin+round(w*layer["x"]/100)+(bw-img.width)//2
        y = margin+round(h*layer["y"]/100)+(bh-img.height)//2
        art.alpha_composite(img,(x,y))
    return art.convert("RGB")

def png(image,dpi):
    buffer = io.BytesIO()
    image.save(buffer,format="PNG",dpi=(dpi,dpi))
    return buffer.getvalue()

def pdf(image,config,product):
    scale = 72/25.4
    b = product["bleed"]*scale
    w,h = config["width"]*scale,config["height"]*scale
    with fitz.open() as doc:
        page = doc.new_page(width=w+2*b,height=h+2*b)
        page.insert_image(page.rect,stream=png(image,product["dpi"]))
        if b:
            page.set_trimbox(fitz.Rect(b,b,b+w,b+h))
            page.set_bleedbox(page.rect)
        return doc.tobytes(deflate=True)

def check_design(product,config,design,rows):
    if len(rows)>8 and config["width"]*config["height"]>40_000:
        raise ValueError("Large-format variable jobs support up to 8 rows per order.")
    cache = {}
    for row in rows or [None]:
        render(config,product,design,row,cache=cache)

def proof_png(product,config,design,row):
    image = render(config,product,design,row)
    margin = pixels(product["bleed"],product["dpi"])
    if margin:
        image = image.crop((margin,margin,image.width-margin,image.height-margin))
    image.thumbnail((1100,850))
    return png(image,product["dpi"])

def production(order, start=1, count=4):
    product,config = order["product"],order["config"]
    proof = order["proofs"][order["approved"]["version"]-1]
    design,rows = design_payload(proof["design"],config)
    examples = rows or [None]
    if not 1<=start<=len(examples):
        raise ValueError("Production batch is outside the approved dataset.")
    prefix = f"{order['id']}_{product['id']}_{order['date'][:10]}_Output"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer,"w",zipfile.ZIP_DEFLATED) as bundle:
        for i,row in enumerate(examples[start-1:start-1+count],start):
            image = render(config,product,design,row)
            base = f"{prefix}/{prefix}_{i:03d}"
            bundle.writestr(base+".png",png(image,product["dpi"]))
            bundle.writestr(base+".pdf",pdf(image,config,product))
            if buffer.tell()>45_000_000:
                raise ValueError("This archive exceeds the 45 MB production batch limit.")
    return prefix,buffer.getvalue()
