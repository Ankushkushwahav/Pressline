from .store import query

def item(id, name, description, width, height, setup, base, area, materials, bleed=3):
    return dict(id=id,name=name,description=description,width=width,height=height,
                setup=setup,base=base,area=area,materials=dict(materials),bleed=bleed,
                dpi=300,template={"text":name.upper(),"color":"#182220","background":"#f2eee2"})

DEFAULTS = [
    item("stickers","Labels & stickers","Die-cut labels for packaging, products and small runs.",70,50,600,16,5,[("Matte vinyl",100),("Gloss vinyl",115),("Kraft paper",92)]),
    item("race","Race & event numbers","Numbered bibs with variable data for every participant.",180,120,950,28,4,[("Synthetic paper",100),("Tyvek",135)]),
    item("mtb","MTB boards","Durable handlebar plates for trail and race days.",150,100,1200,105,7,[("Polypropylene",100),("Flexible PVC",118)]),
    item("stamps","Stamps","Personalised stamps for packaging and stationery.",55,25,1100,680,13,[("Wood mount",100),("Self-inking",155)],0),
    item("trophies","Trophies","Personalised award faces for events and teams.",110,170,1300,850,22,[("Clear acrylic",100),("Brushed metal",148)],0),
    item("laser","Laser-cut work","Custom engraved panels for signage and displays.",140,100,1200,220,14,[("Birch plywood",100),("Acrylic",137)],0),
]

def catalogue():
    overrides = {row["id"]:row["body"] for row in query("catalog")}
    return [overrides.get(product["id"],product) for product in DEFAULTS]

def quote(product, config):
    try:
        w,h,n = (config[k] for k in ("width","height","quantity"))
        material = config["material"]
        orient = config["orientation"]
        if any(type(x) is not int for x in (w,h,n)) or not (15<=w<=300 and 15<=h<=300 and 1<=n<=10000):
            raise ValueError()
        if orient not in ("portrait","landscape") or material not in product["materials"]:
            raise ValueError()
    except (TypeError, KeyError, ValueError):
        raise ValueError("Choose a listed material, dimensions from 15–300 mm and quantity from 1–10,000.")
    w,h = sorted((w,h),reverse=orient=="landscape")
    config = dict(width=w,height=h,quantity=n,material=material,orientation=orient)
    discount = 20 if n>=500 else 12 if n>=100 else 0
    raw = (product["base"]*10000+w*h*product["area"])*product["materials"][material]
    subtotal = product["setup"]+(raw*n*(100-discount)+50_000_000)//100_000_000
    vat = (subtotal+2)//5
    return config,dict(net=subtotal,vat=vat,total=subtotal+vat,discount=discount,unit=round((subtotal+vat)/n,2))
