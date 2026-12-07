"""Drawing primitives shared by the two vector atlases."""
import csv
import json
import math
from pathlib import Path
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A2, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'final_dataset'
PILOT = ROOT / 'Article/pilot/2026-12-04-households'
MAP = json.loads((ROOT/'Maps/Draft 03/Synthoria Draft 03.geojson').read_text())['features']
ASSET = {f['properties']['id']: f for f in MAP if 'id' in f['properties']}
W,H = landscape(A2)
INK='#203c3c'; MUTED='#4b6263'; GREEN='#26735e'; PALE='#edf4ef'; BLUE='#167b94'; GOLD='#ab651d'; PAPER='#fffef9'
for key,file in [('T','Times New Roman'),('B','Times New Roman Bold')]:
    pdfmetrics.registerFont(TTFont(key,str(ROOT/'Article/.build/preview-fonts'/(file+'.ttf'))))
def pdf(path,title):
    c=canvas.Canvas(str(path),pagesize=(W,H),invariant=1)
    c.setTitle(title);c.setAuthor('Synthoria Township');return c
def text(c,x,y,s,size=12,bold=False,col=INK,align='left'):
    c.setFillColor(HexColor(col));c.setFont('B' if bold else 'T',size)
    {'left':c.drawString,'center':c.drawCentredString,'right':c.drawRightString}[align](x,y,str(s))
def line(c,x,y,X,Y,col=INK,w=1):
    c.setLineWidth(w);c.setStrokeColor(HexColor(col));c.line(x,y,X,Y)
def rect(c,x,y,w,h,fill=None,edge=INK,lw=1):
    c.setStrokeColor(HexColor(edge));c.setLineWidth(lw)
    if fill:c.setFillColor(HexColor(fill))
    c.rect(x,y,w,h,fill=bool(fill),stroke=1)
def poly(c,pts,fill=None,edge=INK,lw=1,close=True):
    p=c.beginPath();p.moveTo(*pts[0])
    for v in pts[1:]:p.lineTo(*v)
    if close:p.close()
    c.setStrokeColor(HexColor(edge));c.setLineWidth(lw)
    if fill:c.setFillColor(HexColor(fill))
    c.drawPath(p,fill=bool(fill),stroke=1)
def para(c,x,y,s,width,size=13,lead=None,col=INK):
    lead=lead or size*1.26; row=''
    for word in s.split():
        a=(row+' '+word).strip()
        if row and pdfmetrics.stringWidth(a,'T',size)>width:
            text(c,x,y,row,size,col=col);y-=lead;row=word
        else:row=a
    if row:text(c,x,y,row,size,col=col);y-=lead
    return y
def head(c,title,sub,index):
    rect(c,0,0,W,H,PAPER,PAPER);text(c,42,H-49,title,32,True);text(c,43,H-78,sub,15,col=MUTED)
    text(c,W-42,H-45,index,15,True,GREEN,'right');line(c,42,H-94,W-42,H-94,GREEN,2)
def section(c,x,y,title):
    text(c,x,y,title,19,True,GREEN)
def bar(c,x,y,s,n=5):
    line(c,x,y,x+n*s,y,INK,2)
    for q in [0,n/2,n]:line(c,x+q*s,y-3,x+q*s,y+4,INK)
    text(c,x,y-15,'0',10);text(c,x+n*s,y-15,f'{n} m',10,align='right')
def rows(file):
    with file.open() as f:return list(csv.DictReader(f))
