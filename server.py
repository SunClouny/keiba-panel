#!/usr/bin/env python3
import hashlib, hmac, json, os, secrets, sqlite3, threading, time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from bets import expand, settle, TYPES

ROOT = Path(__file__).resolve().parent
DB = os.environ.get('PANEL_DB', str(ROOT / 'panel.sqlite3'))
JST = timezone(timedelta(hours=9))
LOCK = threading.RLock()
def now(): return datetime.now(timezone.utc)
def db():
    c = sqlite3.connect(DB, timeout=10); c.row_factory = sqlite3.Row; c.execute('PRAGMA foreign_keys=ON'); return c
def init():
    with db() as c:
        c.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY, day TEXT NOT NULL, password TEXT NOT NULL, current TEXT, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), name TEXT NOT NULL, token TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS races(id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), venue TEXT NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL, start TEXT NOT NULL, results TEXT, UNIQUE(room,venue,number));
        CREATE TABLE IF NOT EXISTS bets(id TEXT PRIMARY KEY, race TEXT NOT NULL REFERENCES races(id), member TEXT NOT NULL REFERENCES members(id), kind TEXT NOT NULL, mode TEXT NOT NULL, groups_json TEXT NOT NULL, stake INTEGER, comment TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS edits(id INTEGER PRIMARY KEY, bet TEXT NOT NULL, member TEXT NOT NULL, before_json TEXT NOT NULL, after_json TEXT NOT NULL, at TEXT NOT NULL);
        ''')
        race_columns = {r['name'] for r in c.execute('PRAGMA table_info(races)')}
        if 'results_version' not in race_columns:
            c.execute('ALTER TABLE races ADD COLUMN results_version INTEGER NOT NULL DEFAULT 0')
        columns = {r['name'] for r in c.execute('PRAGMA table_info(rooms)')}
        if 'group_id' not in columns:
            c.execute('ALTER TABLE rooms ADD COLUMN group_id TEXT')
            c.execute('ALTER TABLE rooms ADD COLUMN invite_hash TEXT')
            # Older rooms had no group boundary; isolate each one on migration.
            for row in c.execute('SELECT id FROM rooms WHERE group_id IS NULL').fetchall():
                c.execute('UPDATE rooms SET group_id=? WHERE id=?', (ident(), row['id']))
def ident(): return secrets.token_urlsafe(18)
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def clean_text(x, maximum):
    if not isinstance(x, str) or len(x.strip()) > maximum: raise ValueError('文字数または入力形式が不正です')
    return x.strip()
def stamp(): return now().isoformat()
def closed(day): return now() >= datetime.fromisoformat(day).replace(tzinfo=JST) + timedelta(days=1)
def started(r): return now() >= datetime.fromisoformat(r['start']).astimezone(timezone.utc)
def ticket(r):
    return {'id':r['id'], 'member':r['member'], 'kind':r['kind'], 'mode':r['mode'], 'groups':json.loads(r['groups_json']), 'stake':r['stake'], 'comment':r['comment'], 'published':bool(r['published']), 'updated':r['updated']}
def purge(c, room):
    c.execute("DELETE FROM bets WHERE published=0 AND race IN (SELECT id FROM races WHERE room=? AND julianday(start)<=julianday(?))", (room,stamp()))
def validate_bet(data):
    kind=data.get('kind'); mode=data.get('mode'); groups=data.get('groups'); combos=expand(kind,mode,groups)
    if len(combos)>5000: raise ValueError('組合せが多すぎます')
    stake=data.get('stake');
    if stake is not None and (type(stake) is not int or stake < 100 or stake > 10000000 or stake % 100): raise ValueError('金額は100円単位で入力してください')
    return kind,mode,json.dumps(groups,ensure_ascii=False),stake,clean_text(data.get('comment',''),500)
def validate_results(data):
    if not isinstance(data,dict): raise ValueError('結果形式が不正です')
    result={}
    for kind, entries in data.items():
        if kind not in TYPES or not isinstance(entries,list) or len(entries)>5000: raise ValueError('結果の券種または形式が不正です')
        dest={}
        for i, e in enumerate(entries,1):
            label=f'{kind} {i}行目'
            if not isinstance(e,dict) or e.get('status') not in ('hit','refund'): raise ValueError(label+'：的中または返還を選択してください')
            if type(e.get('amount')) is not int or not 0<e['amount']<=100000000: raise ValueError(label+'：100円あたりの額は1以上の整数で入力してください')
            nums=e.get('numbers')
            try: canonical=expand(kind,'通常',[[x] for x in nums] if isinstance(nums,list) else [])
            except ValueError as exc: raise ValueError(label+'：'+str(exc)) from exc
            key='-'.join(map(str,canonical[0]))
            if key in dest: raise ValueError(label+'：同じ券種・組合せが重複しています')
            if e['status']=='refund' and e['amount']!=100: raise ValueError(label+'：返還は100円あたり100円です')
            dest[key]={'status':e['status'],'amount':e['amount']}
        result[kind]=dest
    return result
class ConflictError(Exception): pass
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass
    def send_json(self, status, obj):
        raw=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.end_headers(); self.wfile.write(raw)
    def read(self):
        length=int(self.headers.get('Content-Length','0'))
        if length>100000: raise ValueError('データが大きすぎます')
        v=json.loads(self.rfile.read(length) or b'{}')
        if not isinstance(v,dict): raise ValueError('入力形式が不正です')
        return v
    def auth(self,c,room):
        token=self.headers.get('Authorization','').removeprefix('Bearer ')
        row=c.execute('SELECT * FROM members WHERE room=? AND token=?',(room,digest(token))).fetchone()
        if not token or not row: raise PermissionError('参加者として入室してください')
        return row
    def auth_any(self,c):
        token=self.headers.get('Authorization','').removeprefix('Bearer ')
        if not token: raise PermissionError('参加者として入室してください')
        member=c.execute('SELECT m.*,r.group_id FROM members m JOIN rooms r ON r.id=m.room WHERE m.token=?',(digest(token),)).fetchone()
        if not member: raise PermissionError('参加者として入室してください')
        return member
    def do_GET(self):
        try:
            path=urlparse(self.path).path
            if path=='/api/history':
                with db() as c:
                    member=self.auth_any(c)
                    rows=c.execute('SELECT id,day,created FROM rooms WHERE group_id=? AND day<? ORDER BY day DESC,created DESC',(member['group_id'],now().astimezone(JST).date().isoformat())).fetchall()
                    self.send_json(200,{'rooms':[dict(x) for x in rows]})
                return
            if path=='/api/state':
                room=parse_qs(urlparse(self.path).query).get('room',[''])[0]
                with LOCK, db() as c:
                    member=self.auth(c,room); purge(c,room)
                    rm=c.execute('SELECT id,day,current FROM rooms WHERE id=?',(room,)).fetchone()
                    races=[dict(x) for x in c.execute('SELECT * FROM races WHERE room=? ORDER BY start,venue,number',(room,))]
                    members=[dict(x) for x in c.execute('SELECT id,name FROM members WHERE room=? ORDER BY created',(room,))]
                    bs=[]
                    for b in c.execute('SELECT b.* FROM bets b JOIN races r ON r.id=b.race WHERE r.room=? AND (b.published=1 OR b.member=?) ORDER BY b.updated',(room,member['id'])):
                        t=ticket(b); t['race']=b['race']; race=next(x for x in races if x['id']==b['race'])
                        if race['results'] is not None and b['published']:
                            res=json.loads(race['results']); t['settlement']=settle(expand(t['kind'],t['mode'],t['groups']),res.get(t['kind'],{}),t['stake']) if t['kind'] in res else None
                        t['edits']=[dict(x) for x in c.execute('SELECT before_json,after_json,at FROM edits WHERE bet=? ORDER BY id',(b['id'],))]; bs.append(t)
                    for race in races: race['results']=json.loads(race['results']) if race['results'] is not None else None
                    self.send_json(200,{'room':dict(rm),'me':member['id'],'members':members,'races':races,'bets':bs,'serverTime':stamp(),'closed':closed(rm['day'])})
                return
            name='index.html' if path=='/' else path.lstrip('/')
            if name not in ('index.html','app.js','style.css'): self.send_error(404); return
            raw=(ROOT/'static'/name).read_bytes(); self.send_response(200); self.send_header('Content-Type',{'html':'text/html','js':'application/javascript','css':'text/css'}[name.rsplit('.',1)[-1]]+'; charset=utf-8'); self.send_header('X-Content-Type-Options','nosniff'); self.end_headers(); self.wfile.write(raw)
        except PermissionError as e: self.send_json(401,{'error':str(e)})
        except Exception as e: self.send_json(400,{'error':str(e)})
    def do_POST(self):
        try:
            data=self.read(); path=urlparse(self.path).path
            with LOCK, db() as c:
                if path=='/api/create':
                    day=clean_text(data.get('day'),10); datetime.strptime(day,'%Y-%m-%d')
                    if closed(day): raise ValueError('終了した開催日の部屋は作成できません')
                    name=clean_text(data.get('name'),40)
                    if not name: raise ValueError('名前を入力してください')
                    rid=ident(); mid=ident(); token=ident(); invite=secrets.token_urlsafe(32)
                    # A valid existing membership continues that private group's history.
                    group=self.auth_any(c)['group_id'] if self.headers.get('Authorization','').startswith('Bearer ') and self.headers.get('Authorization','')!='Bearer ' else ident()
                    c.execute('INSERT INTO rooms(id,day,password,current,created,group_id,invite_hash) VALUES (?,?,?,?,?,?,?)',(rid,day,'',None,stamp(),group,digest(invite))); c.execute('INSERT INTO members VALUES (?,?,?,?,?)',(mid,rid,name,digest(token),stamp())); self.send_json(200,{'room':rid,'token':token,'invite':invite}); return
                if path=='/api/join':
                    rid=data.get('room'); name=clean_text(data.get('name'),40); invite=data.get('invite')
                    target=c.execute('SELECT invite_hash FROM rooms WHERE id=?',(rid,)).fetchone()
                    if not name or not isinstance(invite,str) or not target or not target['invite_hash'] or not hmac.compare_digest(target['invite_hash'],digest(invite)):
                        raise PermissionError('招待情報が無効です')
                    mid=ident(); token=ident(); c.execute('INSERT INTO members VALUES (?,?,?,?,?)',(mid,rid,name,digest(token),stamp())); self.send_json(200,{'room':rid,'token':token}); return
                if path=='/api/history/join':
                    member=self.auth_any(c); rid=data.get('room')
                    target=c.execute('SELECT id,day FROM rooms WHERE id=? AND group_id=?',(rid,member['group_id'])).fetchone()
                    if not target or not closed(target['day']): raise PermissionError('履歴を閲覧できません')
                    mid=ident(); token=ident(); c.execute('INSERT INTO members VALUES (?,?,?,?,?)',(mid,rid,member['name'],digest(token),stamp())); self.send_json(200,{'room':rid,'token':token}); return
                if path=='/api/invite/migrate':
                    # Generate one invitation for an older migrated room only.
                    member=self.auth(c,data.get('room'))
                    target=c.execute('SELECT invite_hash FROM rooms WHERE id=?',(member['room'],)).fetchone()
                    if target['invite_hash']: raise ValueError('招待URLは発行済みです')
                    invite=secrets.token_urlsafe(32); c.execute('UPDATE rooms SET invite_hash=? WHERE id=?',(digest(invite),member['room'])); self.send_json(200,{'invite':invite}); return
                rid=data.get('room'); member=self.auth(c,rid); rm=c.execute('SELECT * FROM rooms WHERE id=?',(rid,)).fetchone(); purge(c,rid)
                if path=='/api/select':
                    race=data.get('race');
                    if not c.execute('SELECT 1 FROM races WHERE room=? AND id=?',(rid,race)).fetchone(): raise ValueError('レースが見つかりません')
                    c.execute('UPDATE rooms SET current=? WHERE id=?',(race,rid))
                elif path=='/api/race':
                    if closed(rm['day']): raise ValueError('開催日は終了しました')
                    venue=clean_text(data.get('venue'),30); title=clean_text(data.get('title',''),100); number=data.get('number'); start=data.get('start')
                    if not venue or type(number) is not int or not 1<=number<=12: raise ValueError('競馬場と1〜12Rを入力してください')
                    dt=datetime.fromisoformat(start)
                    if dt.tzinfo is None or dt.astimezone(JST).date().isoformat()!=rm['day']: raise ValueError('発走時刻は開催日の日本時間で入力してください')
                    race=data.get('id')
                    if race:
                        old=c.execute('SELECT * FROM races WHERE id=? AND room=?',(race,rid)).fetchone()
                        if not old: raise ValueError('レースがありません')
                        if started(old) and dt.astimezone(timezone.utc)>now(): raise ValueError('発走済みの時刻を未来には変更できません')
                        c.execute('UPDATE races SET venue=?,number=?,title=?,start=? WHERE id=?',(venue,number,title,dt.isoformat(),race))
                    else:
                        race=ident(); c.execute('INSERT INTO races(id,room,venue,number,title,start,results) VALUES (?,?,?,?,?,?,NULL)',(race,rid,venue,number,title,dt.isoformat())); c.execute('UPDATE rooms SET current=? WHERE id=?',(race,rid))
                elif path in ('/api/bet','/api/delete'):
                    race=c.execute('SELECT * FROM races WHERE id=? AND room=?',(data.get('race'),rid)).fetchone()
                    if not race or closed(rm['day']): raise ValueError('レースがないか開催日が終了しています')
                    bid=data.get('id'); old=c.execute('SELECT * FROM bets WHERE id=? AND race=? AND member=?',(bid,race['id'],member['id'])).fetchone() if bid else None
                    if bid and not old: raise ValueError('買い目が見つかりません')
                    if path=='/api/delete':
                        if not old or started(race): raise ValueError('発走後は削除できません')
                        c.execute('DELETE FROM bets WHERE id=?',(bid,))
                    else:
                        v=validate_bet(data); publish=bool(data.get('publish'))
                        if started(race) and (not old or not old['published']): raise ValueError('発走後は新規追加・公開できません')
                        if old:
                            pub=old['published'] or publish
                            c.execute('UPDATE bets SET kind=?,mode=?,groups_json=?,stake=?,comment=?,published=?,updated=? WHERE id=?',(*v,int(pub),stamp(),bid))
                            if started(race):
                                new=c.execute('SELECT * FROM bets WHERE id=?',(bid,)).fetchone(); c.execute('INSERT INTO edits(bet,member,before_json,after_json,at) VALUES(?,?,?,?,?)',(bid,member['id'],json.dumps(ticket(old),ensure_ascii=False),json.dumps(ticket(new),ensure_ascii=False),stamp()))
                        else: c.execute('INSERT INTO bets VALUES (?,?,?,?,?,?,?,?,?,?)',(ident(),race['id'],member['id'],*v,int(publish),stamp()))
                elif path=='/api/results':
                    race=c.execute('SELECT * FROM races WHERE id=? AND room=?',(data.get('race'),rid)).fetchone()
                    if not race or closed(rm['day']) or not started(race): raise ValueError('結果は発走後、開催日中に入力できます')
                    version=data.get('version')
                    if type(version) is not int or version < 0: raise ValueError('結果の版が不正です。最新情報を読み込んでください')
                    validated=validate_results(data.get('results'))
                    updated=c.execute('UPDATE races SET results=?, results_version=results_version+1 WHERE id=? AND results_version=?',(json.dumps(validated,ensure_ascii=False),race['id'],version))
                    if updated.rowcount != 1: raise ConflictError('他の参加者が結果を更新しました。入力を控えてから最新の結果を読み込み、内容を確認してください')
                else: self.send_json(404,{'error':'見つかりません'}); return
                self.send_json(200,{'ok':True})
        except PermissionError as e: self.send_json(401,{'error':str(e)})
        except ConflictError as e: self.send_json(409,{'error':str(e)})
        except (ValueError, TypeError, KeyError, sqlite3.IntegrityError, json.JSONDecodeError) as e: self.send_json(400,{'error':str(e) or '入力が不正です'})
        except Exception: self.send_json(500,{'error':'サーバーエラー'})
if __name__=='__main__':
    init(); host=os.environ.get('PANEL_HOST','127.0.0.1'); port=int(os.environ.get('PORT','8000')); print(f'http://{host}:{port}',flush=True); ThreadingHTTPServer((host,port),Handler).serve_forever()
