"""Gate A2: PYTHONPATH=src python tests/gate_balance.py maps 10000 | games greedy 20000 | games opportunist 20000

Lands are dealt at random one by one, so there are no starting areas: measured are turn position, seat and a connected start."""
import sys,json,random,hashlib,time,collections
from concurrent.futures import ProcessPoolExecutor
from pactbreaker import worldgen
from pactbreaker.settings import make,SHAPE_CHOICES
from pactbreaker.bots import BOTS
from pactbreaker.dice import SecretDice
from pactbreaker.engine import Game
from pactbreaker.simulate import play
def onemap(seed):
    r=random.Random(seed); p=r.randint(2,6); n=r.choice([24]*3+list(range(max(12,p*4),61))); sh=r.choice(SHAPE_CHOICES)
    try: s=make('standard',players=p,territories=n,shape=sh)
    except ValueError as e: return dict(k='refused',why=str(e)[:80])
    t=time.time()
    try: w=worldgen.generate(s,worldgen.encode(s,seed))
    except Exception as e: return dict(k='crash',why=repr(e)[:200],seed=seed,s=(p,n,sh))
    f=worldgen.fairness(w,p); same=worldgen.generate(s,w.code)==w if seed%20==0 else True
    return dict(k='ok' if f['ok'] and same else 'unfair',why='; '.join(f['reasons'])[:200] or ('' if same else 'not the same twice'),seed=seed,s=(p,n,sh),ms=(time.time()-t)*1000)
def onegame(a):
    bot,seed=a; s=make('standard',players=4,territories=24,shape=SHAPE_CHOICES[seed%len(SHAPE_CHOICES)])
    try:
        w=worldgen.generate(s,worldgen.encode(s,seed)); g=Game.new(s,w,SecretDice(hashlib.sha256(f'gate-a2:{bot}:{seed}'.encode()).digest()),names=list('ABCD')); own=list(g.state.owner)
        link=[sum(own[a]==own[b]==i for a,b in w.edges) for i in range(4)]
        play(g,{i:BOTS[bot](seed=seed*1000+i*17) for i in range(4)},200_000); st=g.state; win=st.winner
        lead=collections.Counter(); 
        return dict(win=win,pos=list(st.order).index(win),shape=s.shape,rounds=st.round,luck=sorted(range(4),key=lambda i:(-link[i],hash((seed,i)))).index(win))
    except Exception as e: return dict(err=repr(e)[:200],seed=seed)
if __name__=='__main__':
    kind=sys.argv[1]; N=int(sys.argv[-1]); t=time.time()
    with ProcessPoolExecutor(5) as ex:
        if kind=='maps':
            R=list(ex.map(onemap,range(1,N+1),chunksize=25)); c=collections.Counter(r['k'] for r in R); print('maps',dict(c)); ms=sorted(r['ms'] for r in R if 'ms' in r); print('ms median',ms[len(ms)//2],'max',ms[-1])
            bad=[r for r in R if r['k'] in('unfair','crash')]; print(collections.Counter((r['why'][:90]) for r in bad).most_common(8)); print(collections.Counter(tuple(r['s']) for r in bad).most_common(8)); print([r['why'] for r in R if r['k']=='refused'][:2])
        else:
            R=list(ex.map(onegame,[(sys.argv[2],i) for i in range(1,N+1)],chunksize=50)); E=[r for r in R if 'err' in r]; R=[r for r in R if 'win' in r]; n=len(R)
            pc=lambda key,rows=R:[round(100*sum(r[key]==i for r in rows)/max(1,len(rows)),1) for i in range(4)]
            print(sys.argv[2],'games',n,'errors',len(E),E[:2]); print(' turn position',pc('pos'),'seat',pc('win'),'connected start best..worst',pc('luck')); q=sorted(r['rounds'] for r in R); print(' rounds median',q[n//2],'p90',q[n*9//10],'max',q[-1])
            for sh in SHAPE_CHOICES: rows=[r for r in R if r['shape']==sh]; print('  ',sh,len(rows),pc('pos',rows))
    print('seconds',round(time.time()-t))
