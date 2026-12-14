"""Vector-only K-line evidence atlas. Run from the verified evidence directory's parent."""
import json,os,sys
from pathlib import Path
for key in ('PIL_DIR','PKG'):
    if os.environ.get(key):sys.path.append(os.environ[key])
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor
pdfmetrics.registerFont(TTFont('Han',os.getenv('FONT','/System/Library/Fonts/Supplemental/Arial Unicode.ttf')))
doc=Canvas('W25_01A_HYSTERESIS_AND_S1_KLINE_CHECK.pdf',pagesize=(1024,684),invariant=1)
doc.setTitle('W25-01A  |  迟滞状态与白线余仓')
navy='#102337';paper='#F5F6F2';slate='#516470';cyan='#4FD5CB';gold='#FFC558'
muted='#A1BDCC';red='#FA727C';green='#3BD5A2';grid='#2F475C'
states=[gold,'#34CA95','#FC8D45','#EC516C']
def read(n):return json.loads(Path('evidence',n+'.json').read_bytes())
def box(x,y,w,h,color):
    doc.setFillColor(HexColor(color));doc.rect(x,y,w,h,fill=1,stroke=0)
def text(x,y,t,n=12,color=navy,align=0,limit=980):
    w=pdfmetrics.stringWidth(t,'Han',n)
    x-=align*w
    assert x>=0 and x+w<=1024 and w<=limit,(t,w,x)
    doc.setFont('Han',n);doc.setFillColor(HexColor(color));doc.drawString(x,y,t)
def line(x,y,u,v,col,width=.6):
    doc.setStrokeColor(HexColor(col));doc.setLineWidth(width);doc.line(x,y,u,v)
def header(j,code,title,sub):
    box(0,0,1024,684,paper)
    text(35,651,'QGQM    /    W25-01A      +      '+('01   阶段识别' if j<=5 else '02   高分 S1 路径'),11,slate)
    text(985,651,f'研究专用       {j:02d}   /   08',11,slate,1)
    text(35,608,code+'    '+title,24)
    text(36,581,sub,12,slate)
    box(30,161,964,401,navy)
def chart(bars,s1=False,markers=None):
    left=99;right=969;n=len(bars);step=(right-left)/n
    x=lambda i:left+step*(i+.5)
    O,H,L,C,V=('oa','ha','la','ca','raw_v') if s1 else ('open','high','low','close','raw_volume')
    lo=min(min(b[L],b['wl'],b['yl']) for b in bars)
    hi=max(max(b[H],b['wl'],b['yl']) for b in bars)
    Y=lambda v:313+177*(v-lo)/(hi-lo)
    mv=max(b[V] for b in bars)
    text(47,537,'因果连续价',11,muted)
    text(145,537,'白线  双重 EMA10',11,'#FFFFFF')
    text(275,537,'黄线  四周期均线',11,gold)
    text(420,537,'阳线',11,red);text(467,537,'阴线',11,green)
    if not s1:
        for j,label in enumerate(('黄  筑底','绿  上升','橙  转弱','红  防守')):
            box(615+89*j,538,8,8,states[j]);text(628+89*j,537,label,10,'#E6F1F6')
    else:text(965,537,'竖线标出收盘信号与次日可成交开盘',11,muted,1)
    for j in range(5):
        level=lo+(hi-lo)*j/4
        line(left,Y(level),right,Y(level),grid)
        text(89,Y(level)-3,f'{level:.2f}',10,muted,1)
    for i,b in enumerate(bars):
        col=red if b[C]>=b[O] else green
        width=step*.68
        line(x(i),Y(b[L]),x(i),Y(b[H]),col,.85)
        box(x(i)-width/2,Y(min(b[C],b[O])),width,max(.8,abs(Y(b[C])-Y(b[O]))),col)
        box(x(i)-width/2,256,width,41*b[V]/mv,col)
        if i:
            for k,col in [('wl','#FFFFFF'),('yl',gold)]:
                line(x(i-1),Y(bars[i-1][k]),x(i),Y(b[k]),col,1.45)
    text(89,269,'成交量',10,muted,1)
    for j in range(6):
        i=round((n-1)*j/5)
        text(x(i),173,bars[i]['date'],9,muted,.5)
    if s1:
        for label,day,col,h,dx in markers:
            if not day:continue
            i=next(i for i,b in enumerate(bars) if b['date']==day)
            line(x(i),244,x(i),501,col,1)
            text(x(i)+dx,505+h,label,10.5,col,.5)
        for j,(k,title) in enumerate([('safe','强势条件'),('damage','风险条件')]):
            text(89,226-20*j,title,10,muted,1)
            for i,b in enumerate(bars):
                box(x(i)-step/2,225-20*j,step-.65,10,(cyan if j==0 else red) if b[k] else grid)
    else:
        for j,(k,title) in enumerate([('historical','原始 C3.1'),('old','校正 C3.1'),('p1','新迟滞')]):
            text(89,235-18*j,title,10,muted,1)
            for i,b in enumerate(bars):
                box(x(i)-step/2,234-18*j,step+.08,11,states[b[k]])
def footer(title,desc,src):
    text(35,125,title,16)
    text(35,94,desc,12,slate)
    line(35,65,990,65,'#C9D5D4')
    text(35,38,src,10,slate);doc.showPage()

l=read('legacy');events={r['date']:r for r in read('design')['events']}
notes=['窗口起点已在白线下。其后两线走低，末段反弹收回白线，仍受黄线压制。',
       '五月低点后出现一轮上行。六月的大阴仍在双线上方，不能仅凭阴线实体推断趋势结束。',
       '六月冲高后快速回落。大阴跌破两线，七月低点距高位较远，后续反弹需重新确认。',
       '六月高点后放量跌破双线。七月反弹起初仍在两线下方，窗口末端才重新站上两线。',
       '十二月高位后转弱，一月长阴落在两线下方。二月低点后逐步修复，末段两线靠拢。']
for j,(code,bars) in enumerate(read('top5').items(),1):
    hist,old,new=[l['per'][code][k] for k in ('historical','old','p1')]
    header(j,code,f"换色 {old['switches']} → {new['switches']} 次     单日闪回 {old['flip']} → {new['flip']} 次",
           f"原始换色排名第 {j}，共 {hist['switches']} 次。标题按校正量纲后的全期有效日统计，图示原始换色最密的 {len(bars)} 个连续有效日。")
    chart(bars)
    i=max(range(20,len(bars)),key=lambda j:1-bars[j]['close']/bars[j]['open'])
    b=bars[i];vr=b['raw_volume']*20/sum(t['raw_volume'] for t in bars[i-20:i])
    footer(notes[j-1],f"窗内前 20 日后最大阴线实体出现在 {b['date']}，开收跌幅 {1-b['close']/b['open']:.2%}，当日股数为此前 20 日均量的 {vr:.2f} 倍。",
        '资料   W23 注册 DEV / legacy60     |     2014 至 2016 有效日     |     价格只供结构分析，量柱为原始股数，色带按收盘时点。')
for j,(day,bars) in enumerate(sorted(read('s1plots').items()),6):
    r=events[day]
    header(j,r['code']+'    '+day,'首次减半，余仓跟随白线',
        f"前 30 个交易日涨幅 {bars[30]['ca']/bars[0]['ca']-1:+.2%}     信号日开盘至收盘 {bars[30]['ca']/bars[30]['oa']-1:+.2%}     量比 {r['vr20']:.2f}     防卖飞 {r['score']} / 5     旧指令 "+('全清' if r['actual_old_intent']=='FULL_EXIT' else '减半'))
    chart(bars,True,[('S1',day,gold,0,-6),('半仓成交',r['old_full_open'],cyan,11,19),
                     ('破白',r['exit_signal'],gold,0,-11),('余仓成交',r['last_fill'],cyan,11,19)])
    why=('窗口结束仍在白线上，余仓按末日收盘计价，未实现。' if r['tail_open'] else
         f"{r['exit_signal']} 收盘破白，{r['last_fill']} 开盘退出。")
    footer(f"全清 {r['first_return']:+.2%}      余仓 {r['runner_or_mark']:+.2%}      合计 {r['new_gross']:+.2%}      全持有 {r['T20']:+.2%}",
           why+'  下方两行只标识条件，首次减半后仅按白线跟踪。',
           '资料   DESIGN_2 / W24 事件     |     均相对信号日收盘，观察 20 个有效日，未扣费。未模拟入场及其止损，不用于收益晋级。')
doc.save()
