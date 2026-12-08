"""Vector chart renderer. JSON is the only input; no market or service access."""
from argparse import ArgumentParser
import math
import os
from pathlib import Path
import json

from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

W,H=1210,795
L,R=141,1135
MAIN=(320,559)
VOL=(181,280)
JBOX=(56,140)
TITLE='ZGE-Font'
BG='#0E1624'
GRID='#243349'
MUTED='#A4B6CC'
WHITE='#ECF2FC'
YELLOW='#FFD166'
UP='#F16B67'
DOWN='#56D6AA'
BLUE='#81BBFF'
PURPLE='#CDBBFF'
MARKS=('资','转','暴','破','★暴突','★建仓','超B1','B1','★B2','B3','▼假破','▼S1')
MARK_LEGEND=('资金进场','转势','暴力 K','突破','暴突共振','建仓波','超 B1','B1 低吸','B2 确认',
             'B3 中继','3/4 量假破','天量 S1')
COLORS=(YELLOW,BLUE,UP,BLUE,PURPLE,YELLOW,DOWN,DOWN,DOWN,DOWN,UP,UP)
LABEL={'TRUE_BIG_MEAT':'真大肉续涨','ONE_DAY_LEFT_TAIL':'一日游左尾','OTHER':'其他已观察',
       'UNOBSERVED':'结局未观察'}


def col(hex_color):
    return HexColor(hex_color)


def label(c,x,y,s,size=10,color=WHITE,align='left',font=TITLE):
    c.setFont(font,size)
    c.setFillColor(col(color))
    if align=='right':
        c.drawRightString(x,y,s)
    elif align=='center':
        c.drawCentredString(x,y,s)
    else:
        c.drawString(x,y,s)


def line(c,x1,y1,x2,y2,color=GRID,width=.7,dash=None):
    c.setStrokeColor(col(color))
    c.setLineWidth(width)
    c.setDash(dash or [])
    c.line(x1,y1,x2,y2)
    c.setDash([])


def box(c,x,y,w,h,color):
    c.setFillColor(col(color))
    c.rect(x,y,w,h,stroke=0,fill=1)


def group(c,title,bounds,subtitle):
    y0,y1=bounds
    label(c,38,y1-8,title,14)
    label(c,38,y1-24,subtitle,8,MUTED)
    line(c,37,y0-10,R+38,y0-10)


def display(v,formatter):
    return '—' if v is None else formatter(v)


def pct(v):
    return display(v,lambda x:f'{x:+.2%}')


def px(i):
    return L+(i+.5)*(R-L)/41


def yval(value,bounds,domain):
    return bounds[0]+(value-domain[0])*(bounds[1]-bounds[0])/(domain[1]-domain[0])


def grid(c,bounds,domain,fraction=(0,.25,.5,.75,1),fmt=lambda x:f'{x:.2f}'):
    for level in fraction:
        num=domain[0]+(domain[1]-domain[0])*level
        y=yval(num,bounds,domain)
        line(c,L,y,R,y)
        label(c,R+13,y-3,fmt(num),8,MUTED)


def run_curve(c,data,name,bounds,domain,color,width):
    for i,(left,right) in enumerate(zip(data,data[1:])):
        a,b=left.get(name),right.get(name)
        if a is not None and b is not None:
            line(c,px(i),yval(a,bounds,domain),px(i+1),yval(b,bounds,domain),color,width)


def summary(c,row,ordinal,total):
    group_color=DOWN if row['path_label']=='TRUE_BIG_MEAT' else UP if row['path_label']=='ONE_DAY_LEFT_TAIL' else BLUE
    label(c,38,H-38,row['code'],30,WHITE,font='Helvetica-Bold')
    label(c,232,H-41,row['event_date']+f"  |  涨幅第 {row['rank']:03d} 名",17)
    label(c,R,H-40,LABEL[row['path_label']],22,group_color,'right')
    market=f"市场 {row['market_regime']}  |  {'共同池内' if row['in_common_pool'] else '共同池外'}  |  {row['window_bars_observed']}/41 根有观测"
    label(c,232,H-62,market,10,MUTED)
    label(c,R,H-62,row['partition_scope'],9,MUTED,'right',font='Helvetica')
    values=(('T 日涨幅',pct(row['event_ret_1d'])),('H5 净收益',pct(row['h5_net'])),
            ('H10 净收益',pct(row['h10_net'])),('H10 最大浮盈',pct(row['h10_mfe'])),
            ('H10 最大浮亏',pct(row['h10_mae'])),('T+1 开盘',{'BUYABLE':'代理可买','UP_LIMIT':'涨停拒买',
             'UNKNOWN_BASE':'基准不明','NOT_MATURE':'未成熟','MISSING_OR_SUSPENDED':'缺失/停牌'}.get(row['t1_open_status'],'不可核')))
    for i,(heading,value) in enumerate(values):
        x=38+i*189
        box(c,x,H-115,176,40,'#152137')
        label(c,x+12,H-90,heading,8,MUTED)
        label(c,x+12,H-108,value,15,BLUE if i==0 else WHITE)
    line(c,38,H-126,R+38,H-126)
    label(c,38,18,'SH_SZ_FULL_A_SIGNED_20Y  |  60bp 严格开盘代理  |  空档保留  |  PIT 未认证',8,MUTED)
    label(c,R+28,18,f'{ordinal:02d} / {total:02d}',9,MUTED,'right',font='Helvetica')


def marks(c,data):
    for j,(short,caption,color) in enumerate(zip(MARKS,MARK_LEGEND,COLORS,strict=True)):
        y=656-j*7.5
        label(c,38,y,caption,7.4,MUTED)
        line(c,L,y+2,R,y+2,GRID,.35)
        for i,day in enumerate(data):
            m=day.get('tag_mask')
            if m is not None and m&(1<<j):
                if j in (6,7,9):
                    x=px(i)
                    line(c,x-8,y-1,x-10,y+2,color,.75)
                    line(c,x-10,y+2,x-7,y+2,color,.75)
                label(c,px(i)+1,y,short,7,color,'center')


def price_panel(c,data):
    observed=[b for b in data if b.get('bar_observed')]
    raw_lows=[b['low'] for b in observed]+[b[k] for b in observed for k in ('white','yellow') if b[k] is not None]
    raw_highs=[b['high'] for b in observed]+[b[k] for b in observed for k in ('white','yellow') if b[k] is not None]
    lo,hi=min(raw_lows),max(raw_highs)
    pad=max((hi-lo)*.06,lo*.005,.001)
    domain=(lo-pad,hi+pad)
    group(c,'日线',MAIN,'比例前复权')
    grid(c,MAIN,domain)
    for i,b in enumerate(data):
        if not b.get('bar_observed'):
            continue
        color=UP if b['close']>=b['open'] else DOWN
        o,cl,h,l=(yval(b[k],MAIN,domain) for k in ('open','close','high','low'))
        line(c,px(i),l,px(i),h,color,1)
        box(c,px(i)-5.7,min(o,cl),11.4,max(1,abs(o-cl)),color)
    run_curve(c,data,'white',MAIN,domain,WHITE,1.65)
    run_curve(c,data,'yellow',MAIN,domain,YELLOW,1.6)
    label(c,38,MAIN[1]-49,'● 白线',9,WHITE)
    label(c,38,MAIN[1]-64,'● 黄线',9,YELLOW)
    for j,name in enumerate(('DUAL_BULL','DUAL_BEAR','DUAL_BULL_DIVERGING')):
        for i,b in enumerate(data):
            if (b.get('tag_mask') or 0)&(1<<(12+j)):
                box(c,px(i)-5,MAIN[0]-3-j*5,10,2,('#E4BC71','#56D6AA','#81BBFF')[j])
    label(c,38,MAIN[0]-11,'双线 多 / 空 / 发散',7,MUTED)


def volume_panel(c,data):
    group(c,'成交量',VOL,'原生成交股数')
    peak=max(1,max(b['volume'] or 0 for b in data))*1.08
    domain=(0,peak)
    grid(c,VOL,domain,fraction=(0,.5,1),fmt=lambda n:f'{n/1e6:.1f}M')
    for i,b in enumerate(data):
        if not b.get('bar_observed'):
            continue
        o,c0,v=b['open'],b['close'],b['volume']
        height=yval(v,VOL,domain)-VOL[0]
        box(c,px(i)-5.7,VOL[0],11.4,max(1,height),UP if c0>=o else DOWN)
        ratio,prior=b.get('vol_ratio5'),b.get('vol_ratio_prev')
        if prior is not None and prior>=1.68:
            label(c,px(i),min(VOL[1]+7,VOL[0]+height+5),'倍',8,YELLOW,'center')
        elif ratio is not None and ratio<=.60:
            label(c,px(i),VOL[0]+height+3,'地',7,BLUE,'center')
    label(c,38,VOL[1]-44,'倍 ≥1.68× 昨量',7.5,YELLOW)
    label(c,38,VOL[1]-58,'地 ≤0.60× 前 MA5',7.5,BLUE)


def kdj_panel(c,data):
    group(c,'KDJ J',JBOX,'RSV9 / 3K−2D')
    js=[b['j'] for b in data if b.get('j') is not None]
    domain=(min([-20,*js]),max([110,*js]))
    grid(c,JBOX,domain,fraction=(0,.5,1),fmt=lambda x:f'{x:.0f}')
    cut=yval(13,JBOX,domain)
    line(c,L,cut,R,cut,YELLOW,.85,[4,3])
    label(c,R+13,cut+2,'J=13',8,YELLOW)
    run_curve(c,data,'j',JBOX,domain,BLUE,1.5)
    for i in (0,5,10,15,20,25,30,35,40):
        day=data[i].get('date')
        label(c,px(i),32,('T=0 ' if i==20 else '')+(day[5:] if day else '—'),8,YELLOW if i==20 else MUTED,'center')


def draw(c,item,idx,total):
    data=item['path']
    if len(data)!=41 or not data[20].get('bar_observed') or data[20].get('offset')!=0:
        raise ValueError('INVALID_41_SESSION_WINDOW')
    box(c,0,0,W,H,BG)
    box(c,px(20)-9,JBOX[0],18,666-JBOX[0],'#2A2835')
    summary(c,item,idx,total)
    marks(c,data)
    price_panel(c,data)
    volume_panel(c,data)
    kdj_panel(c,data)
    line(c,px(20),JBOX[0],px(20),666,YELLOW,1.1,[5,3])
    c.showPage()


def main():
    p=ArgumentParser()
    p.add_argument('json',type=Path)
    p.add_argument('out',type=Path)
    p.add_argument('--font',default=os.environ.get('ATLAS_CJK_FONT','/System/Library/Fonts/STHeiti Light.ttc'))
    a=p.parse_args()
    pdfmetrics.registerFont(TTFont(TITLE,a.font,subfontIndex=0))
    data=json.loads(a.json.read_text())
    if not data or a.out.exists():
        raise ValueError('EMPTY_ATLAS_OR_OUTPUT_ALREADY_EXISTS')
    pdf=canvas.Canvas(str(a.out),pagesize=(W,H),pageCompression=True,invariant=True)
    pdf.setTitle('V4 W5-R03 Top200 ZGE Contrast Atlas')
    pdf.setAuthor('V4 Research')
    for i,item in enumerate(data,1):
        draw(pdf,item,i,len(data))
    pdf.save()


if __name__=='__main__':
    main()
