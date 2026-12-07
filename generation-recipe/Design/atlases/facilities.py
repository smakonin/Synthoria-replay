"""Facility atlas in local metric coordinates, using the Draft 03 mapped assets."""
from drawing import *
from math import hypot
import site_geometry as site
ORIGIN=ASSET['SYN-MILL01']['geometry']['coordinates'][0][0]
def metric(p):return (p[0]-ORIGIN[0])*72400,(p[1]-ORIGIN[1])*111200
def geom(asset):
    g=ASSET[asset]['geometry'];points=g['coordinates']
    return list(map(metric,points[0] if g['type']=='Polygon' else [points] if g['type']=='Point' else points))
road=site.service_road(geom('ST-SERVICE')[-1], geom('SYN-SUB01')[0][1])
class View:
    def __init__(self,c,x,y,s):
        self.c=c;self.x=x;self.y=y;self.s=s
    def p(self,a,b):return self.x+a*self.s,self.y+b*self.s
    def box(self,a,b,w,h,fill=PALE,edge=INK):
        rect(self.c,*self.p(a,b),w*self.s,h*self.s,fill,edge,1.2)
    def path(self,pts,edge=INK,lw=1,fill=None,close=False):
        poly(self.c,[self.p(*p) for p in pts],fill,edge,lw,close)
    def txt(self,a,b,msg,size=13,bold=False,col=INK,align='center'):
        text(self.c,*self.p(a,b),msg,size,bold,col,align)
    def pointer(self,x,y,n):
        xx,yy=self.p(x,y);self.c.setFillColor(HexColor(INK));self.c.circle(xx,yy,10,stroke=0,fill=1);text(self.c,xx,yy-4,n,11,True,'#ffffff','center')
def notes(c,title,items,x=1130,y=H-141):
    section(c,x,y,title);y-=33
    for name,body in items:
        text(c,x,y,name,16,True);y=para(c,x,y-21,body,W-x-62,15,20)-18
    assert y>45,(title,y)
def frame(c,title,sub,idx):
    head(c,title,sub,f'FACILITY ATLAS    {idx:02d} / 05')
    line(c,1100,83,1100,H-118,'#afc2b7')
def foot(c,txt):
    line(c,42,62,W-42,62,GREEN)
    text(c,42,38,'Synthoria Township   /   Facility drawings',12,True);text(c,W-42,38,txt,12,align='right')
def finish(c,key):
    c.bookmarkPage(key);c.addOutlineEntry(key,key);c.showPage()
def parcel_view(c,site,s,x,y):
    ring=geom(site);a,b,_,d=ring[:4];w=math.dist(a,b);h=math.dist(a,d)
    v=View(c,x,y,s);v.box(0,0,w,h,'#f3f2e6');v.box(-9,-2,7,h+4,'#d9dbd7','#99a294')
    v.txt(-5.5,h+3,'Riverside Hwy',12)
    def local(k):
        return [(((xx-a[0])*(b[0]-a[0])+(yy-a[1])*(b[1]-a[1]))/w,
                 ((xx-a[0])*(d[0]-a[0])+(yy-a[1])*(d[1]-a[1]))/h) for xx,yy in geom(k)]
    return v,w,h,local
def arrow(v,a,b):
    v.path([a,b],GREEN,2);dx,dy=b[0]-a[0],b[1]-a[1];ll=hypot(dx,dy)
    for sign in (-1,1):v.path([b,(b[0]-(dx+sign*.6*dy)/ll*1.2,b[1]-(dy-sign*.6*dx)/ll*1.2)],GREEN,2)
def station_store(c):
    frame(c,'Grasshoppers  /  Forecourt','Gas station and convenience store • parcel SYN-GAS01 • Riverside Highway, north bank',1)
    v,w,h,local=parcel_view(c,'SYN-GAS01',12,198,228)
    v.box(4,5,w-10,h-10,'#e9e7df')
    pts=local('GAS-RD-IN01');v.path(pts,'#c3c6bb',6*v.s);v.path(pts,'#78887c',1)
    v.box(*site.CANOPY,'#e0ebea',BLUE);v.txt(24,36,'Fuel canopy',15,True)
    for box in site.ISLANDS:
        u=box[0]+box[2]/2
        v.box(*box,'#d2ccba');v.txt(u,26,'P',13,True)
    v.box(*site.STORE,'#e6dcc7');v.txt(50,34,'Convenience store',13,True)
    v.box(*site.CUSTOMER_WALK,'#edead6');v.txt(50,24.9,'Customer walk',11)
    v.box(*site.DELIVERY,'#ede9d7');v.txt(51,45,'Delivery apron',11)
    for box in site.STORE_BAYS:v.box(*box,'#f7f6ef')
    v.txt(48,14.7,'Store parking',13)
    for a,b in [((4,29),(10,29)),((10,30),(10,42)),((13,45),(34,45)),((37,40),(37,18)),((34,11),(12,11)),((10,13),(10,24))]:arrow(v,a,b)
    xx,yy=local('F2-SP-GAS01')[0];v.pointer(xx,yy,'M')
    bar(c,198,178,v.s,10)
    notes(c,'Station operations',[('Arrival','The existing separate highway driveway serves both directions. The sketch assumes a loop around two pump islands and a pedestrian approach on the store side.'),('Store and services','The next sheet enlarges the 20 × 14 m store. Its footprint, the canopy, pump islands, parking and delivery apron are layout assumptions.'),('M  •  Meter','The mapped cabinet supplies SYN-M-GAS01 from the 150 kVA site transformer. The electricity record uses whole-station kW; refrigeration, pumps and lighting shown here occupy that meter boundary.'),('Neighbouring EV parcel','The public charging lot lies immediately beyond the upper parcel edge. It has its own highway entrance and separate meter.')])
    foot(c,'Sources: Mapped site and driveway polygons · Grasshoppers site register');finish(c,'Gas station')
    frame(c,'Grasshoppers  /  Store floor','Convenience store • assumed 280 m² gross floor area • enlarged interior',2)
    v=View(c,98,259,46);v.box(0,0,20,14,'#fbf8eb')
    for a,b,wid,hei,title in [(0,9,5,5,'Walk-in cooler'),(5,9,4,5,'Walk-in freezer'),(9,9,5,5,'Receiving / stock'),(14,10,3,4,'Staff'),(17,10,3,4,'Utility'),(15,6,5,4,'Washrooms')]:
        v.box(a,b,wid,hei,'#e2ece5');v.txt(a+wid/2,b+hei*.54,title,14,True)
        if title in ('Staff','Utility'):
            v.path([(a,11.75),(a,12.7)],PAPER,3)
            v.path([(a,11.75),(a+.85,11.95)],MUTED,1)
        else:
            dx=a+wid*.45;v.path([(dx,b),(dx+.92,b)],PAPER,3);v.path([(dx,b),(dx+.18,b+.85)],MUTED,1)
    for j in range(3):
        v.box(5.6+j*2.85,2,.9,4.5,'#ded7bf')
    v.txt(8.9,7.4,'Sales floor and aisles',17,True)
    v.box(.7,2,2,5,'#dcecf0');v.txt(1.7,4.2,'Chill',13,True)
    v.box(15.4,1.5,3.5,2,'#d9d1bc');v.txt(17.2,2.3,'Checkout',14,True)
    v.box(13,7.1,1.5,1,'#ded7bf');v.txt(12.6,6.55,'Coffee / hot food',12)
    v.path([(12,0),(13.7,0)],PAPER,4);v.path([(12,0),(12.2,1.4)],MUTED,1)
    v.txt(12.8,-.55,'Customer entry',14);v.path([(10.4,14),(12,14)],PAPER,4);v.txt(11.2,14.45,'Deliveries',13)
    for start in (1,4,7,15):v.path([(start,0),(start+2,0)],BLUE,4)
    for x in (4,10,14):
        for y in (1.2,5.1,8.4):
            v.txt(x,y,'L',13,True,GOLD)
    bar(c,98,184,46)
    notes(c,'Interior assumptions',[('Customer route','The south entrance opens onto the sales floor, with checkout nearest the exit and coolers along the west wall. The main walk connects the front entrance, aisles and washrooms.'),('Staff and deliveries','Stock enters from the rear apron. The rear strip accommodates chilled and frozen stock, staff facilities and utility equipment.'),('Symbols','Blue lines are windows. L marks a representative lighting position. Dark blocks are counters and shelving. Equipment positions illustrate the aggregate demand model.'),('Electrical accounting','The electricity series represents the complete site. No individual fixture, refrigeration case or pump rating is inferred from the site meter.')])
    foot(c,'Source: Grasshoppers site register · interior partitioning and equipment locations are modelling assumptions');finish(c,'Convenience store')
def ev(c):
    frame(c,'Public EV lot  /  Parking layout','Four public Level 2 stalls • adjacent to Grasshoppers • separate site SYN-EV01',3)
    v,w,h,local=parcel_view(c,'SYN-EV01',12.5,214,225);drive=local('EV-RD-IN01')
    v.box(*site.EV_PAVEMENT,'#e8e6dd');v.path(drive,'#c3c6bb',6*v.s)
    # Stalls face upper edge of the aisle; keep chargers adjacent to their paired stalls.
    for j,box in enumerate(site.EV_BAYS):
        xx=box[0];v.box(*box,'#f5f5e9');v.txt(xx+1.8,29.5,str(j+1),18,True)
    v.box(*site.EV_WALK,'#d3e4db')
    for box,title in zip(site.PEDESTALS,'AB'):
        xx=box[0]+box[2]/2;v.box(*box,GREEN);v.txt(xx,36.5,'Charger '+title,12,True)
    v.box(*site.TRANSFER,'#f1ead1')
    for j in range(6):v.path([(30.4,27+j),(32.8,28+j)],'#b6ab82',.8)
    v.txt(29,18.5,'Two-way manoeuvring aisle',14)
    for a,b in [((4,27),(12,27)),((12,27),(16,24)),((16,23),(26,23)),((26,21),(14,21)),((14,21),(6,25))]:arrow(v,a,b)
    xx,yy=local('F2-SP-EV01')[0];v.pointer(xx,yy,'M');bar(c,210,172,v.s,10)
    notes(c,'Charging and circulation',[('Four stalls, two pedestals','Dual-port charger A serves stalls 1–2; B serves 3–4. Each modelled port draws up to 6.6 kW during a charging session.'),('Access','The EV driveway joins Riverside Highway independently of the gas forecourt. Arrows show inbound and outbound movements through the same entrance.'),('Geometry assumptions','Each assumed bay is 3.6 × 6.2 m. The striped transfer area and walkway are shown separately from the four chargeable spaces. Bay dimensions, sidewalks and charger positions are design assumptions.'),('M  •  Meter','SYN-M-EV01 uses its own 75 kVA transformer. The four port channels sum to lot demand. The simulation permits simultaneous charging on all four ports.')])
    foot(c,'Sources: Mapped parcel, driveway and meter · public EV charging model');finish(c,'EV parking lot')
def clipview(c,x,y,w,h):
    c.saveState();p=c.beginPath();p.rect(x,y,w,h);c.clipPath(p,stroke=0)
def roadpath(v):
    v.path(road,'#bd8750',6*v.s)
    v.c.saveState();v.c.setDash(5,4);v.path(road,'#fff9e9',1);v.c.restoreState()
def mill(c):
    frame(c,'Faux Mill  /  Production and freight','Sawmill buildings, yards and material handling • 6.23 ha • dedicated feeder F1',4)
    v=View(c,75,255,3.45);v.path(geom('SYN-MILL01'),GREEN,1.5,'#f1f1e4',True)
    clipview(c,42,202,1037,860)
    for asset in ['ST-SERVICE','MILL-RD-LOG01']:
        v.path(geom(asset),'#c3c3b7',5*v.s)
    for asset in ['SYN-RAIL01','MILL-RAIL-SP01']:
        v.path(geom(asset),'#656964',3)
        c.saveState();c.setDash(4,5);v.path(geom(asset),'#c5c0ab',1);c.restoreState()
    for asset,label in [('MILL-YD-WOOD01','Lumber loading'),('MILL-YD-LOG01','Log receiving'),('MILL-YD-TRUCK01','Truck staging'),('MILL-PARK01','Staff parking')]:
        points=geom(asset);v.path(points,'#98967e',1.2,'#e5e1ca',True)
        a,b=points[0];X,Y=points[2];v.txt((a+X)/2,(b+Y)/2,label,12,True)
    # Inferred process buildings occupy free space between mapped freight and water infrastructure.
    for a,b,w,h,k,name in site.MILL_BUILDINGS:
        v.box(a,b,w,h,'#d7e5da',GREEN);v.txt(a+w/2,b+h/2+1,k,12,True,GREEN);v.txt(a+w/2,b+h/2-4,name,11,True)
    for a,b in [((190,57),(190,64)),((180,97),(180,109)),((156,118),(105,118)),((74,141),(74,152)),((48,160),(43,160)),((43,160),(43,86)),((43,86),(82,86)),((102,79),(102,77))]:
        arrow(v,a,b)
    roadpath(v)
    for asset,label,offset in [('MILL-PUMP01','River pump',(0,5)),('F1-TX-MILL01','Transformer',(-9,4))]:
        xx,yy=geom(asset)[0];v.box(xx-1,yy-1,2,2,BLUE);v.txt(xx+offset[0],yy+offset[1],label,10,True)
    v.txt(127,212,'Proposed service road',12,True,GOLD);v.txt(150,14,'Loading spur',12)
    c.restoreState();bar(c,75,170,v.s,50);text(c,1048,1030,'N ↑',16,True,align='right')
    notes(c,'From log to shipment',[('01–02  •  Saw and planer halls','Logs travel from the receiving pad into the saw hall for breakdown and trimming. The adjacent planer hall provides a finishing line; conveyors connect the processing blocks.'),('03–04  •  Kilns and sheds','The kiln bank, dry storage and planer form the drying/finishing group. Green arrows illustrate internal handling links; product sequences can vary by order.'),('05–08  •  Support and dispatch','The workshop supports repairs. Site services, office and packing occupy distinct buildings. Packed lumber reaches the mapped wood loading pad beside the rail spur.'),('Existing site controls','Receiving, loading, truck staging, parking, rail, river pump and transformer follow the township map. The mill meter includes the pump.'),('New geometry','The eight numbered building footprints and material-handling links are inferred. The ochre service road starts at the mapped terminus of Mill Access Road and connects to West Hydro on sheet 05.')])
    foot(c,'Sources: Faux Mill freight and electrical records ·  proposed buildings shown in green');finish(c,'Sawmill')
def corridor(c):
    frame(c,'West Bank  /  Mill–substation service road','Proposed service alignment • local metric projection • north up',5)
    v=View(c,521,174,1.63)
    clipview(c,45,145,1025,875)
    for asset in ['SYN-MILL01','SYN-SUB01']:
        v.path(geom(asset),GREEN,1.7,'#e5ecdd',True)
    for asset in ['MILL-PARK01','MILL-YD-LOG01','MILL-YD-WOOD01','MILL-YD-TRUCK01']:
        v.path(geom(asset),MUTED,1,'#e6e1cf',True)
    for asset in ['SYN-RAIL01','MILL-RAIL-SP01']:v.path(geom(asset),'#687579',2)
    v.path(geom('ST-SERVICE'),'#adb4a9',6*v.s);v.path(geom('MILL-RD-LOG01'),'#adb4a9',3*v.s)
    for f in MAP:
        if f['properties'].get('layer')=='public_river_shoreline':
            for seg in f['geometry']['coordinates']:v.path([metric(p) for p in seg],'#86b7c4',1.8)
    roadpath(v)
    for i,n in [(0,'A'),(5,'B'),(-1,'C')]:v.pointer(*road[i],n)
    v.txt(120,53,'Faux Mill',22,True);v.txt(-177,420,'West Hydro',17,True,align='left');v.txt(100,3,'Mill loading spur',13)
    c.restoreState();text(c,1030,1000,'N ↑',15,True);bar(c,65,114,v.s,100)
    length=sum(math.dist(a,b) for a,b in zip(road,road[1:]))
    notes(c,'Service-road alignment',[('A  •  Mill Access Road','Branch from the existing access-road terminus at staff parking. The new lane passes west of the office, then turns toward the northwest corner of the mill site.'),('B  •  West Bank corridor','Continue northwest across the schematic West Bank corridor, outside the log receiving and rail loading areas.'),('C  •  Station entrance','Approach the proposed south-side station entrance. The road ends at the yard boundary.'),('Model assumptions',f'The ochre centreline measures approximately {length:.0f} m. Its nominal width is 6 m. Curvature, grade, drainage, land ownership and ground conditions are unverified. This is an illustrative route in the synthetic township.'),('Drawing conventions','Green outlines are mapped facility boundaries. Grey lanes are existing mapped mill access and freight routes. Blue lines trace mapped shorelines where visible.')])
    foot(c,'Sources: Mapped roads, sites, shoreline and rail geometry · proposed corridor uses the same local coordinates');finish(c,'Service road')
def run():
    c=pdf(OUT/'synthoria-facility-layouts.pdf','Synthoria • Facility layouts and service road')
    station_store(c);ev(c);mill(c);corridor(c);c.save()
if __name__=='__main__':run()
