import json, tempfile, threading, unittest
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import server

class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); server.DB=cls.tmp.name+'/test.sqlite3'; cls.clock=datetime(2026,5,3,2,tzinfo=timezone.utc); server.now=lambda:cls.clock
        server.init()
    @classmethod
    def tearDownClass(cls): cls.tmp.cleanup()
    def call(self,path,data=None,token=None):
        import io
        h=object.__new__(server.Handler); h.path=path
        raw=json.dumps(data).encode() if data is not None else b''
        h.rfile=io.BytesIO(raw); h.wfile=io.BytesIO(); h.headers={'Content-Length':str(len(raw)),'Authorization':'Bearer '+token if token else ''}
        h.send_response=lambda status:setattr(h,'status',status)
        h.send_header=lambda *args:None; h.end_headers=lambda:None
        (h.do_POST if data is not None else h.do_GET)()
        return h.status,json.loads(h.wfile.getvalue())
    def test_workflow(self):
        type(self).clock=datetime(2026,5,3,2,tzinfo=timezone.utc)
        _,a=self.call('/api/create',{'name':'A','day':'2026-05-03'}); room=a['room']; t=a['token']
        _,b=self.call('/api/join',{'room':room,'name':'B','invite':a['invite']}); tb=b['token']
        def post(path,**kw): return self.call(path,{'room':room,**kw},t)
        self.assertEqual(post('/api/race',venue='東京',number=1,title='',start='2026-05-03T12:00:00+09:00')[0],200)
        _,s=self.call('/api/state?room='+room,token=t); race=s['room']['current']
        data={'race':race,'kind':'馬連','mode':'BOX','groups':[[1,2,3]],'stake':200,'comment':'','publish':False}
        self.assertEqual(post('/api/bet',**data)[0],200)
        _,own=self.call('/api/state?room='+room,token=t); _,other=self.call('/api/state?room='+room,token=tb)
        self.assertEqual(len(own['bets']),1); self.assertEqual(len(other['bets']),0)
        bid=own['bets'][0]['id']; self.assertEqual(post('/api/bet',**data)[0],200); data.update(id=bid,publish=True); self.assertEqual(post('/api/bet',**data)[0],200)
        _,other=self.call('/api/state?room='+room,token=tb); self.assertEqual(len(other['bets']),1)
        type(self).clock=datetime(2026,5,3,3,1,tzinfo=timezone.utc)
        self.assertEqual(post('/api/delete',id=bid,race=race)[0],400)
        _,purged=self.call('/api/state?room='+room,token=t); self.assertEqual(len(purged['bets']),1)
        data['comment']='発走後変更'; self.assertEqual(post('/api/bet',**data)[0],200)
        self.assertEqual(post('/api/results',race=race,version=0,results={'馬連':[{'numbers':[1,2],'status':'hit','amount':350},{'numbers':[1,3],'status':'refund','amount':100}]})[0],200)
        _,other=self.call('/api/state?room='+room,token=tb); self.assertEqual(len(other['bets'][0]['edits']),1); self.assertEqual([x['personal'] for x in other['bets'][0]['settlement']],[700,200,0])
        type(self).clock=datetime(2026,5,3,15,0,tzinfo=timezone.utc)
        self.assertEqual(post('/api/bet',**data)[0],400)
        _,s=self.call('/api/state?room='+room,token=tb); self.assertTrue(s['closed'])
    def test_invitation_and_history_access(self):
        type(self).clock=datetime(2026,5,3,2,tzinfo=timezone.utc)
        _,old=self.call('/api/create',{'name':'元参加者','day':'2026-05-03'})
        oldroom=old['room']; oldtoken=old['token']
        self.assertEqual(self.call('/api/history')[0],401)
        self.assertEqual(self.call('/api/state?room='+oldroom)[0],401)
        self.assertEqual(self.call('/api/join',{'room':oldroom,'name':'第三者'})[0],401)
        self.assertEqual(self.call('/api/join',{'room':oldroom,'name':'第三者','invite':'wrong'})[0],401)
        self.assertEqual(self.call('/api/history/join',{'room':oldroom})[0],401)
        self.assertEqual(self.call('/api/race',{'room':oldroom,'venue':'東京','number':1,'title':'','start':'2026-05-03T12:00:00+09:00'})[0],401)
        self.assertEqual(self.call('/api/race',{'room':oldroom,'venue':'東京','number':1,'title':'','start':'2026-05-03T12:00:00+09:00'},oldtoken)[0],200)
        _,oldstate=self.call('/api/state?room='+oldroom,token=oldtoken); race=oldstate['room']['current']
        bet={'room':oldroom,'race':race,'kind':'単勝','mode':'通常','groups':[[1]],'stake':100,'comment':'','publish':True}
        self.assertEqual(self.call('/api/bet',bet)[0],401)
        self.assertEqual(self.call('/api/select',{'room':oldroom,'race':race})[0],401)
        self.assertEqual(self.call('/api/bet',bet,oldtoken)[0],200)
        _,outsider=self.call('/api/create',{'name':'別グループ','day':'2026-05-03'})
        self.assertEqual(self.call('/api/state?room='+oldroom,token=outsider['token'])[0],401)
        type(self).clock=datetime(2026,5,4,0,tzinfo=timezone.utc)
        self.assertEqual(self.call('/api/history/join',{'room':oldroom},outsider['token'])[0],401)
        self.assertNotIn(oldroom,[x['id'] for x in self.call('/api/history',token=outsider['token'])[1]['rooms']])
        # A new room made by an existing group member inherits the group.
        _,new=self.call('/api/create',{'name':'元参加者','day':'2026-05-04'},oldtoken)
        _,friend=self.call('/api/join',{'room':new['room'],'name':'招待された友人','invite':new['invite']})
        self.assertIn(oldroom,[x['id'] for x in self.call('/api/history',token=friend['token'])[1]['rooms']])
        _,history=self.call('/api/history/join',{'room':oldroom},friend['token'])
        self.assertEqual(len(self.call('/api/state?room='+oldroom,token=history['token'])[1]['bets']),1)
        self.assertEqual(self.call('/api/state?room='+oldroom,token=friend['token'])[0],401)
        # The original invite remains usable after the event.
        status,late=self.call('/api/join',{'room':oldroom,'name':'後日の参加者','invite':old['invite']})
        self.assertEqual(status,200); self.assertEqual(len(self.call('/api/state?room='+oldroom,token=late['token'])[1]['bets']),1)
        self.assertEqual(self.call('/api/state?room='+oldroom,token=oldtoken)[0],200)
        self.assertEqual(self.call('/api/history/join',{'room':new['room']},friend['token'])[0],401)

    def test_results_validation_concurrency_and_migration(self):
        type(self).clock=datetime(2026,5,3,2,tzinfo=timezone.utc)
        code,owner=self.call('/api/create',{'name':'主催','day':'2026-05-03'}); self.assertEqual(code,200)
        room=owner['room']; token=owner['token']
        _,friend=self.call('/api/join',{'room':room,'name':'友人','invite':owner['invite']})
        self.call('/api/race',{'room':room,'venue':'京都','number':2,'title':'','start':'2026-05-03T12:00:00+09:00'},token)
        _,state=self.call('/api/state?room='+room,token=token); race=state['room']['current']; version=state['races'][0]['results_version']; self.assertEqual(version,0)
        for kind,groups in [('単勝',[[1]]),('馬連',[[1],[2]])]:
            self.assertEqual(self.call('/api/bet',{'room':room,'race':race,'kind':kind,'mode':'通常','groups':groups,'stake':100,'comment':'','publish':True},token)[0],200)
        # An old stored result is preserved by reopening/migrating the database.
        old={'単勝':{'1':{'status':'hit','amount':320}}}
        with server.db() as c: c.execute('UPDATE races SET results=? WHERE id=?',(json.dumps(old),race))
        server.init()
        _,state=self.call('/api/state?room='+room,token=token); self.assertEqual(state['races'][0]['results'],old)
        type(self).clock=datetime(2026,5,3,3,1,tzinfo=timezone.utc)
        def send(results,ver=0,t=token): return self.call('/api/results',{'room':room,'race':race,'version':ver,'results':results},t)
        valid={
          '単勝':[{'numbers':[1],'status':'hit','amount':320},{'numbers':[2],'status':'hit','amount':410}],
          '複勝':[], '枠連':[{'numbers':[2,2],'status':'hit','amount':500}],
          '馬連':[{'numbers':[2,1],'status':'hit','amount':1000},{'numbers':[1,3],'status':'refund','amount':100}],
          'ワイド':[{'numbers':[1,2],'status':'hit','amount':300}],
          '馬単':[{'numbers':[1,2],'status':'hit','amount':600},{'numbers':[2,1],'status':'hit','amount':700}],
          '3連複':[{'numbers':[3,1,2],'status':'hit','amount':1200}],
          '3連単':[{'numbers':[1,2,3],'status':'hit','amount':1500},{'numbers':[1,3,2],'status':'refund','amount':100}]
        }
        self.assertEqual(send(valid)[0],200)
        _,state=self.call('/api/state?room='+room,token=friend['token']); saved=state['races'][0]['results']; self.assertEqual(len(saved),8); self.assertEqual(len(saved['単勝']),2); self.assertEqual(len(saved['馬単']),2); self.assertEqual(saved['馬連']['1-3']['status'],'refund'); self.assertEqual(state['races'][0]['results_version'],1)
        self.assertEqual(send({'単勝':[]},0,friend['token'])[0],409)
        self.assertEqual(self.call('/api/results',{'room':room,'race':race,'results':{}},token)[0],400)
        self.assertEqual(self.call('/api/results',{'room':room,'race':race,'version':1,'results':valid})[0],401)
        for bad in [
            {'馬連':[{'numbers':[1,2],'status':'hit','amount':200},{'numbers':[2,1],'status':'refund','amount':100}]},
            {'馬単':[{'numbers':[1,1],'status':'hit','amount':200}]},
            {'3連単':[{'numbers':[1,2],'status':'hit','amount':200}]},
            {'単勝':[{'numbers':[19],'status':'hit','amount':200}]},
            {'単勝':[{'numbers':[1],'status':'hit','amount':0}]},
            {'単勝':[{'numbers':[1],'status':'refund','amount':200}]},
        ]:
            status,err=send(bad,1); self.assertEqual(status,400); self.assertIn('行目',err['error'])
        _,state=self.call('/api/state?room='+room,token=token); self.assertEqual(state['races'][0]['results'],saved); self.assertEqual(state['races'][0]['results_version'],1)
        # Omitted types are unconfirmed, while an empty confirmed type is all misses.
        self.assertEqual(send({'単勝':[]},1)[0],200)
        _,state=self.call('/api/state?room='+room,token=token); self.assertEqual(state['races'][0]['results'],{'単勝':{}})
        by_kind={b['kind']:b for b in state['bets']}; self.assertEqual(by_kind['単勝']['settlement'][0]['status'],'miss'); self.assertIsNone(by_kind['馬連']['settlement'])

    def test_legacy_race_schema_migration(self):
        import sqlite3
        previous=server.DB
        with tempfile.TemporaryDirectory() as tmp:
            try:
                server.DB=tmp+'/legacy.sqlite3'
                c=sqlite3.connect(server.DB)
                c.executescript("""CREATE TABLE rooms(id TEXT PRIMARY KEY,day TEXT NOT NULL,password TEXT NOT NULL,current TEXT,created TEXT NOT NULL,group_id TEXT,invite_hash TEXT);
                    CREATE TABLE races(id TEXT PRIMARY KEY,room TEXT NOT NULL,venue TEXT NOT NULL,number INTEGER NOT NULL,title TEXT NOT NULL,start TEXT NOT NULL,results TEXT,UNIQUE(room,venue,number));
                    INSERT INTO rooms VALUES('r','2026-05-03','','q','2026-05-03','g','h');
                    INSERT INTO races VALUES('q','r','東京',1,'','2026-05-03T12:00:00+09:00','{"単勝":{"1":{"status":"hit","amount":320}}}');""")
                c.commit();c.close();server.init();server.init()
                with server.db() as db:
                    row=db.execute('SELECT results,results_version FROM races').fetchone()
                    self.assertEqual(row['results_version'],0);self.assertEqual(json.loads(row['results'])['単勝']['1']['amount'],320)
            finally: server.DB=previous

if __name__=='__main__': unittest.main()
