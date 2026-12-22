import bot,time
sent=[];bot.notify=sent.append;bot.CFG["mute_after_trades"]=2;bot.CFG["max_drift_pct"]=.3
bot.CFG["traders"]=[dict(address="0xA",name="Тест",profile=dict(n=9,win=50,med_win=1,med_loss=-1,hold_min=9,dd_month=9,size_med=9,stop_pct=2,coins={}))];A="0xA";b=bot.Bot(":memory:");b.binance.listed=lambda c:c!="NOPE"
def st(**p):return {A:{"marginSummary":{"accountValue":"10000"},"assetPositions":[{"position":{"coin":c,"szi":str(s),"entryPx":str(e),"positionValue":str(abs(s)*e)}} for c,(s,e) in p.items()]}}
q=lambda:b.db.execute("select coin,side,round(ret,3),why from trades order by id").fetchall()
b.step(st(OLD=(5,10)),{"OLD":10});assert not sent and not q()                       # existing positions ignored
b.step(st(OLD=(5,10),ETH=(1,100)),{"OLD":10,"ETH":100.1});assert len(q())==1 and "LONG ETHUSDT" in sent[-1]
b.step(st(OLD=(5,10),ETH=(2,100)),{"OLD":10,"ETH":100.1});assert "збільшив" in sent[-1]
b.step(st(OLD=(5,10)),{"OLD":10,"ETH":102.102});assert abs(q()[0][2]-1.9)<1e-6,q()   # +2% minus 0.1% fee
b.step(st(SOL=(-3,50)),{"OLD":10,"SOL":50});assert q()[1][1]==-1
b.step(st(SOL=(3,49)),{"SOL":49});assert q()[1][3]=="трейдер вийшов" and q()[2][1]==1 # flip
b.step(st(SOL=(3,49)),{"SOL":48});assert q()[2][3]=="спрацював захист" and q()[2][2]<-2  # stop
n=len(q());b.step(st(SOL=(3,49),NOPE=(1,1)),{"SOL":48,"NOPE":1});assert len(q())==n    # not on Binance
b.step(st(SOL=(3,49),AVAX=(1,10)),{"SOL":48,"AVAX":10.05});assert len(q())==n          # drifted 0.5%
b.step(st(SOL=(3,49),kPEPE=(1,1)),{"SOL":48,"kPEPE":1});assert "1000PEPEUSDT" in sent[-1]
b.step({A:None},{"SOL":48});b.step(st(SOL=(3,49)),{"SOL":48});assert len(b.open_trades())==1  # missing price: wait, don't lose
b.step(st(SOL=(3,49)),{"SOL":48,"kPEPE":.97});assert not b.open_trades()
b.db.execute("update trades set ret=-1");n=len(q());b.step(st(LTC=(1,10)),{"SOL":48,"LTC":10});assert len(q())==n and b.muted(A)
print("all tests ok\n");print(sent[0]);print();print(sent[2]);print();print(b.report())

# telegram: first /start owns the bot, strangers are ignored
out=[];U=[{"update_id":1,"message":{"text":"/report","chat":{"id":5,"type":"private"}}},{"update_id":2,"message":{"text":"/start","chat":{"id":7,"type":"private"}}},{"update_id":3,"message":{"text":"/start","chat":{"id":8,"type":"private"}}},{"update_id":4,"message":{"text":"/report","chat":{"id":8,"type":"private"}}},{"update_id":5,"message":{"text":"/report","chat":{"id":7,"type":"private"}}}]
def fake(url,body=None,timeout=10):
    if "getUpdates" in url:return {"result":[u for u in U if u["update_id"]>=body["offset"]]}
    out.append(body)
bot.http=fake;bot.TG.token="x";bot.TG.poll(b.report);bot.TG.at=0;bot.TG.poll(b.report)
assert [o["chat_id"] for o in out]==["7","7"] and "Підсумок" in out[1]["text"],out
bot.TG.chat=None;bot.TG.attach(b.db);assert bot.TG.chat=="7"
print("telegram ok")
