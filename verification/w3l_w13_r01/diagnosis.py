from core import *
def diagnose(x,D):
    c=pd.read_csv(D('CLOSED_DIAGNOSIS.csv'))
    bad=pd.read_csv(D('BUYPOINT_ERROR_CASES.csv'))
    assert len(c)==4145 and (c['平仓净收益%']<0).sum()==1911 and len(bad)==40
    k=['窗口','模型','代码','信号日','买入日','平仓日']
    assert len(c[c.亏损名次<=10].merge(bad,on=k,validate='1:1'))==40
    c['leg']=c.模型.map({'B1-60':'B','OLD28_R1':'O'})
    c=c.merge(x[['date','leg','code','false_floor','no_shrink']],left_on=['信号日','leg','代码'],right_on=['date','leg','code'],validate='1:1')
    assert len(c)==4145 and (c.买入日>c.信号日).all()
    assert (c.false_floor==(c.建仓波.eq('建仓波破低')&c.正向K守低.eq('守低'))).all()
    assert (c.no_shrink==c.平衡K.eq('窄幅未缩量')).all()
    c['net']=c['平仓净收益%']
    c['loss']=(-c.组合净损益).clip(lower=0)
    c['A']=c.false_floor
    c['B']=c.no_shrink&c.leg.eq('B')
    c['group']=np.select([c.A&c.B,c.A,c.B],['both','A_only','B_only'],default='neither')
    take=['窗口','模型','代码','信号日','买入日','平仓日','net','毛收益%','四阶段','建仓波','前导关键K','正向K守低','平衡K','group','组合净损益','bull','亏损名次']
    c.loc[(c.A|c.B)&c.bull,take].to_csv('hit_bulls.csv',index=False)
    c.loc[c.亏损名次<=10,take].to_csv('worst40.csv',index=False)
    stats=[];contrast=[]
    for w,d in c.groupby('窗口'):
        b=d[d.leg=='B']
        for label,sub in [('A_all',d[d.A]),('A_B',b[b.A]),('A_O',d[d.A&d.leg.eq('O')]),('B_B',b[b.B]),
                          ('union_B',b[b.A|b.B]),*list(b.groupby('group'))]:
            scope=d if label=='A_all' else d[d.leg==('O' if label=='A_O' else 'B')]
            stats.append(dict(window=w,tag=label,hits=len(sub),losses=sum(sub.net<0),win=(sub.net>0).mean(),
                mean=sub.net.mean(),loss_mean=sub.loc[sub.net<0,'net'].mean(),loss_pp=100*sub.loss.sum(),
                share=sub.loss.sum()/scope.loss.sum(),dual_share=sub.loss.sum()/d.loss.sum(),
                net_pp=100*sub.组合净损益.sum(),bulls=sub.bull.sum(),worst=(sub.亏损名次<=10).sum(),days=sub.date.nunique()))
        for flag in ['A','B']:
            for date,q in b.groupby('date'):
                if q[flag].nunique()!=2:continue
                h=q.loc[q[flag],'net'];r=q.loc[~q[flag],'net']
                contrast.append(dict(window=w,flag=flag,date=date,hits=len(h),other=len(r),gap=h.mean()-r.mean(),full=len(q)==5))
    pd.DataFrame(stats).to_csv('diagnosis.csv',index=False)
    pd.DataFrame(contrast).to_csv('same_day.csv',index=False)
