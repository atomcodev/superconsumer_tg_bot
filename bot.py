import asyncio, os, sqlite3, logging
from decimal import Decimal, InvalidOperation
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from dotenv import load_dotenv
load_dotenv()
logging.basicConfig(level=logging.INFO)
def valid_username(name): return 1<=len(name)<=32 and all(c.isalnum() or c=='_' for c in name)
def identity(raw, key):
    raw=(raw or '').strip()
    if raw.startswith('@'): raw=raw[1:]
    if not raw or raw=='0': return None, None
    if raw.isdigit() and int(raw)>0: return int(raw), None
    if valid_username(raw): return None, raw
    raise SystemExit(f'{key} must be a numeric Telegram ID or @username')
bot=Bot(os.environ['BOT_TOKEN']); dp=Dispatcher(); r=Router(); dp.include_router(r)
db=sqlite3.connect(os.getenv('DB_PATH','payments.db')); db.row_factory=sqlite3.Row
db.executescript('''CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, owner INTEGER NOT NULL, address TEXT, amount TEXT, coin TEXT, network TEXT, reason TEXT, status TEXT DEFAULT 'PENDING', tx TEXT); CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, request_id INTEGER, actor INTEGER, event TEXT, detail TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE IF NOT EXISTS sessions(actor INTEGER PRIMARY KEY, action TEXT, request_id INTEGER); CREATE TABLE IF NOT EXISTS users(telegram_id INTEGER PRIMARY KEY, username TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, added_by INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE IF NOT EXISTS principals(role TEXT PRIMARY KEY, telegram_id INTEGER UNIQUE, username TEXT); CREATE TABLE IF NOT EXISTS pending_users(username TEXT PRIMARY KEY); CREATE TABLE IF NOT EXISTS seen(telegram_id INTEGER PRIMARY KEY, username TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP); CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);''')
def configure():
    boss_id,boss_name=identity(os.getenv('BOSS_ID',''),'BOSS_ID')
    mgr_id,mgr_name=identity(os.getenv('MANAGER_ID',''),'MANAGER_ID')
    if boss_id is None and not boss_name: raise SystemExit('Set BOSS_ID in .env to a numeric Telegram ID or @username')
    if mgr_id is None and not mgr_name: raise SystemExit('Set MANAGER_ID in .env to a numeric Telegram ID or @username')
    if boss_id and boss_id==mgr_id: raise SystemExit('BOSS_ID and MANAGER_ID must be different')
    if boss_name and mgr_name and boss_name.lower()==mgr_name.lower(): raise SystemExit('Boss and manager usernames must be different')
    for role_name,uid,uname in (('BOSS',boss_id,boss_name),('MANAGER',mgr_id,mgr_name)):
        row=db.execute('SELECT telegram_id FROM principals WHERE role=?',(role_name,)).fetchone()
        if row is None: db.execute('INSERT INTO principals(role,telegram_id,username) VALUES(?,?,?)',(role_name,uid,uname))
        elif uid: db.execute('UPDATE principals SET telegram_id=?,username=COALESCE(?,username) WHERE role=?',(uid,uname,role_name))
        elif uname and not row['telegram_id']: db.execute('UPDATE principals SET username=? WHERE role=?',(uname,role_name))
    if not db.execute("SELECT 1 FROM meta WHERE key='users_seeded'").fetchone():
        for key in ('USER1_ID','USER2_ID'):
            uid,uname=identity(os.getenv(key,''),key)
            if uid:
                if uid in (boss_id,mgr_id): raise SystemExit(f'{key} must differ from the boss and manager')
                db.execute('INSERT OR IGNORE INTO users(telegram_id,username,active,added_by) VALUES(?,?,1,?)',(uid,uname or str(uid),mgr_id or 0))
            elif uname:
                if uname.lower() in {n.lower() for n in (boss_name,mgr_name) if n}: raise SystemExit(f'{key} must differ from the boss and manager')
                db.execute('INSERT OR IGNORE INTO pending_users(username) VALUES(?)',(uname,))
        db.execute("INSERT INTO meta(key,value) VALUES('users_seeded','1')")
    db.commit()
configure()
def principal_id(role_name):
    row=db.execute('SELECT telegram_id FROM principals WHERE role=?',(role_name,)).fetchone()
    return row['telegram_id'] if row else None
def role(uid):
    row=db.execute('SELECT role FROM principals WHERE telegram_id=?',(uid,)).fetchone()
    if row: return row['role']
    return 'USER' if db.execute('SELECT 1 FROM users WHERE telegram_id=? AND active=1',(uid,)).fetchone() else None
def username_of(uid):
    for table in ('principals','users','seen'):
        row=db.execute(f'SELECT username FROM {table} WHERE telegram_id=?',(uid,)).fetchone()
        if row and row['username']: return row['username']
    return str(uid)
def bind(user):
    if not user: return
    uname=(user.username or '').strip().lstrip('@')
    with db:
        db.execute('INSERT INTO seen(telegram_id,username,updated) VALUES(?,?,CURRENT_TIMESTAMP) ON CONFLICT(telegram_id) DO UPDATE SET username=excluded.username,updated=CURRENT_TIMESTAMP',(user.id,uname))
        if uname:
            db.execute("UPDATE seen SET username='' WHERE lower(username)=? AND telegram_id!=?",(uname.lower(),user.id))
            db.execute('UPDATE principals SET telegram_id=? WHERE telegram_id IS NULL AND lower(username)=? AND NOT EXISTS (SELECT 1 FROM principals WHERE telegram_id=?)',(user.id,uname.lower(),user.id))
            if db.execute('SELECT 1 FROM principals WHERE telegram_id=?',(user.id,)).fetchone():
                db.execute('DELETE FROM pending_users WHERE lower(username)=?',(uname.lower(),))
            else:
                pending=db.execute('SELECT username FROM pending_users WHERE lower(username)=?',(uname.lower(),)).fetchone()
                if pending:
                    db.execute('INSERT INTO users(telegram_id,username,active,added_by) VALUES(?,?,1,?) ON CONFLICT(telegram_id) DO UPDATE SET username=excluded.username,active=1',(user.id,pending['username'],principal_id('MANAGER') or 0))
                    db.execute('DELETE FROM pending_users WHERE lower(username)=?',(uname.lower(),))
            if not db.execute('SELECT 1 FROM users WHERE active=1 AND lower(username)=? AND telegram_id!=?',(uname.lower(),user.id)).fetchone():
                db.execute('UPDATE users SET username=? WHERE telegram_id=? AND active=1',(uname,user.id))
def save_user(uid,username,actor):
    if role(uid) in ('BOSS','MANAGER'): return 'protected'
    if not valid_username(username): return 'bad-name'
    if db.execute('SELECT 1 FROM users WHERE active=1 AND lower(username)=? AND telegram_id!=?',(username.lower(),uid)).fetchone(): return 'taken'
    existing=db.execute('SELECT active FROM users WHERE telegram_id=?',(uid,)).fetchone()
    with db:
        db.execute('INSERT INTO users(telegram_id,username,active,added_by) VALUES(?,?,1,?) ON CONFLICT(telegram_id) DO UPDATE SET username=excluded.username,active=1,added_by=excluded.added_by',(uid,username,actor))
        db.execute('DELETE FROM pending_users WHERE lower(username)=?',(username.lower(),))
    return 'updated' if existing and existing['active'] else 'added'
def get(i): return db.execute('SELECT * FROM requests WHERE id=?',(i,)).fetchone()
def audit(i,u,event,detail=''): db.execute('INSERT INTO audit(request_id,actor,event,detail) VALUES(?,?,?,?)',(i,u,event,detail))
def session(u,a,i=0):
    with db: db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?)',(u,a,i))
def clear(u):
    with db: db.execute('DELETE FROM sessions WHERE actor=?',(u,))
STATUS_LABEL={'PENDING':'Pending','APPROVED':'Approved','REJECTED':'Rejected','PAID':'Paid','REVIEW':'Paid — awaiting review'}
def card(p):
    return f"Payment #{p['id']} | {STATUS_LABEL.get(p['status'],p['status'])}\nRequester: @{username_of(p['owner'])}\nAddress: {p['address']}\nAmount: {p['amount']} {p['coin']}\nNetwork: {p['network']}\nReason: {p['reason']}" + (f"\nTXID: {p['tx']}" if p['tx'] else '')
def btn(text,style=None): return KeyboardButton(text=text,style=style) if style else KeyboardButton(text=text)
def ibtn(text,action,i,style=None): return InlineKeyboardButton(text=text,callback_data=f'{action}:{i}',style=style) if style else InlineKeyboardButton(text=text,callback_data=f'{action}:{i}')
def menu_for(k):
    rows={'USER':[[btn('New request','primary')],[btn('My requests')]],'BOSS':[[btn('Pending','primary'),btn('Review')],[btn('History')]],'MANAGER':[[btn('To pay','primary'),btn('History')],[btn('Users')],[btn('Add user','success'),btn('Remove user','danger')]]}[k]
    return ReplyKeyboardMarkup(keyboard=rows,resize_keyboard=True,is_persistent=True,input_field_placeholder='Choose an action')
def entry_for(placeholder): return ReplyKeyboardMarkup(keyboard=[[btn('Cancel','danger')]],resize_keyboard=True,is_persistent=True,input_field_placeholder=placeholder[:64])
def keys(p,u):
    i=p['id']; s=p['status']; k=role(u)
    if k=='BOSS' and s=='PENDING': return InlineKeyboardMarkup(inline_keyboard=[[ibtn('Approve','approve',i,'success'),ibtn('Reject','reject',i,'danger')],[ibtn('Message requester','message',i,'primary')]])
    if k=='BOSS' and s=='REVIEW': return InlineKeyboardMarkup(inline_keyboard=[[ibtn('Confirm','confirm',i,'success')]])
    if k=='MANAGER' and s in ('PENDING','APPROVED'): return InlineKeyboardMarkup(inline_keyboard=[[ibtn('Mark as paid','paid',i,'success')]])
    if u==p['owner'] and s=='PENDING': return InlineKeyboardMarkup(inline_keyboard=[[ibtn('Message boss','reply',i,'primary')]])
async def send(u,p):
    try: await bot.send_message(u,card(p),reply_markup=keys(p,u))
    except Exception: logging.exception('Delivery failed for request %s to %s',p['id'],u); return False
    return True
async def notify(p,recipients):
    failed=[]
    for u in {u for u in recipients if u}:
        if not await send(u,p): failed.append(u)
    if any(not u for u in recipients): failed.append(None)
    return failed
async def allowed(m):
    if m.chat.type!='private' or not m.from_user: return False
    bind(m.from_user)
    if not role(m.from_user.id):
        who=f'@{m.from_user.username} — ' if m.from_user.username else ''
        await m.answer(f'Access denied. {who}Telegram ID {m.from_user.id}. Ask the manager to add you.')
        return False
    return True
@r.message(Command('start','help'))
async def start(m:Message):
    if not await allowed(m): return
    k=role(m.from_user.id)
    title={'USER':'Requester','BOSS':'Approver','MANAGER':'Manager'}[k]
    await m.answer(f'Payment desk\nRole: {title}\n\nUse the buttons below. Cancel stops the current entry.',reply_markup=menu_for(k))
@r.message(Command('cancel'))
async def cancel(m:Message):
    if await allowed(m):
        clear(m.from_user.id); await m.answer('Input cancelled. Existing requests are unchanged.',reply_markup=menu_for(role(m.from_user.id)))
@r.message(Command('request'))
async def request(m:Message):
    if not await allowed(m): return
    if role(m.from_user.id)!='USER': return await m.answer('Requesters only.',reply_markup=menu_for(role(m.from_user.id)))
    session(m.from_user.id,'request'); await m.answer('Send exactly five lines in this order:\nWallet address\nAmount\nCoin\nNetwork\nReason\n\nExample:\n0xYOUR_ADDRESS\n250\nUSDT\nERC20\nMarketing expenses',reply_markup=entry_for('Address, amount, coin, network, reason'))
@r.message(Command('history','myrequests','pending','approved','review','topay'))
async def history(m:Message):
    if not await allowed(m): return
    u=m.from_user.id; k=role(u); raw=m.text.strip(); head=raw.split()[0].split('@')[0].lower(); aliases={'history':'/history','my requests':'/myrequests','pending':'/pending','approved':'/approved','review':'/review','to pay':'/topay','/history':'/history','/myrequests':'/myrequests','/pending':'/pending','/approved':'/approved','/review':'/review','/topay':'/topay'}; cmd=aliases.get(raw.lower(),aliases.get(head,head)); where=[]; args=[]
    if k=='USER': where.append('owner=?'); args.append(u)
    if k=='BOSS' and cmd=='/pending': where.append("status='PENDING'")
    if k=='BOSS' and cmd=='/review': where.append("status='REVIEW'")
    if k=='MANAGER' and cmd=='/topay': where.append("status IN ('PENDING','APPROVED')")
    if k=='MANAGER' and cmd=='/approved': where.append("status='APPROVED'")
    if cmd=='/pending' and k!='BOSS': where.append("status='PENDING'")
    if cmd=='/approved' and k!='MANAGER': where.append("status='APPROVED'")
    rows=db.execute('SELECT * FROM requests'+(' WHERE '+' AND '.join(where) if where else '')+' ORDER BY id DESC LIMIT 20',args).fetchall()
    if not rows: return await m.answer('No matching requests.',reply_markup=menu_for(k))
    await m.answer('Showing up to 20 most recent matching requests.',reply_markup=menu_for(k))
    for p in rows: await send(u,p)
def manager_only(m):
    return role(m.from_user.id)=='MANAGER'
@r.message(Command('users'))
async def users_cmd(m:Message):
    if not await allowed(m): return
    if not manager_only(m): return await m.answer('Manager only.',reply_markup=menu_for(role(m.from_user.id)))
    rows=db.execute('SELECT telegram_id,username FROM users WHERE active=1 ORDER BY username').fetchall()
    pending=db.execute('SELECT username FROM pending_users ORDER BY username').fetchall()
    if not rows and not pending: return await m.answer('No users yet. Use Add user.',reply_markup=menu_for('MANAGER'))
    lines=[]
    if rows: lines.append('Users:\n'+'\n'.join(f"@{row['username']} — {row['telegram_id']}" for row in rows))
    if pending: lines.append('Waiting for them to open the bot:\n'+'\n'.join(f"@{row['username']}" for row in pending))
    await m.answer('\n'.join(lines),reply_markup=menu_for('MANAGER'))
def prompt_add(m):
    session(m.from_user.id,'adduser')
    return m.answer('Send @username, or a numeric ID and username on one line.\n\n@alice\n123456789 alice',reply_markup=entry_for('@username or ID'))
def prompt_remove(m):
    session(m.from_user.id,'removeuser')
    return m.answer('Send the @username or numeric ID to remove.',reply_markup=entry_for('@username or ID'))
async def complete_add(m,parts,in_session=False):
    def board(done):
        if done or not in_session:
            if done: clear(m.from_user.id)
            return menu_for('MANAGER')
        return entry_for('@username or ID')
    if len(parts)==1:
        username=parts[0].lstrip('@')
        if not valid_username(username): return await m.answer('Send @username, or a numeric ID and username.',reply_markup=board(False))
        if db.execute('SELECT 1 FROM principals WHERE lower(username)=?',(username.lower(),)).fetchone(): return await m.answer('That account is the boss or manager.',reply_markup=board(True))
        seen=db.execute("SELECT telegram_id,username FROM seen WHERE lower(username)=? AND username!='' ORDER BY updated DESC",(username.lower(),)).fetchone()
        if seen:
            result=save_user(seen['telegram_id'],seen['username'] or username,m.from_user.id)
            if result=='protected': return await m.answer('That account is the boss or manager.',reply_markup=board(True))
            if result=='taken': return await m.answer('That username is already used by another user.',reply_markup=board(False))
            clear(m.from_user.id)
            return await m.answer(f"Updated @{seen['username']} ({seen['telegram_id']})." if result=='updated' else f"Added @{seen['username']} ({seen['telegram_id']}). They can submit requests.",reply_markup=menu_for('MANAGER'))
        db.execute('INSERT OR IGNORE INTO pending_users(username) VALUES(?)',(username,)); db.commit(); clear(m.from_user.id)
        return await m.answer(f'@{username} will be added when they open this bot and send /start.',reply_markup=menu_for('MANAGER'))
    if len(parts)!=2 or not parts[0].isdigit() or int(parts[0])<=0: return await m.answer('Send @username, or a numeric ID and username.',reply_markup=board(False))
    uid=int(parts[0]); username=parts[1].lstrip('@')
    result=save_user(uid,username,m.from_user.id)
    if result=='protected': return await m.answer('That ID is the boss or manager and cannot be added as a user.',reply_markup=board(True))
    if result=='bad-name': return await m.answer('Username must be 1–32 letters, digits, or underscores.',reply_markup=board(False))
    if result=='taken': return await m.answer('That username is already used by another user.',reply_markup=board(False))
    clear(m.from_user.id)
    await m.answer(f"Updated @{username} ({uid})." if result=='updated' else f"Added @{username} ({uid}). They can submit requests.",reply_markup=menu_for('MANAGER'))
async def complete_remove(m,parts,in_session=False):
    def board(done):
        if done or not in_session:
            if done: clear(m.from_user.id)
            return menu_for('MANAGER')
        return entry_for('@username or ID')
    if len(parts)!=1: return await m.answer('Send one @username or numeric ID.',reply_markup=board(False))
    token=parts[0].lstrip('@')
    if token.isdigit(): row=db.execute('SELECT * FROM users WHERE telegram_id=? AND active=1',(int(token),)).fetchone()
    else: row=db.execute('SELECT * FROM users WHERE lower(username)=? AND active=1',(token.lower(),)).fetchone()
    if not row:
        if token.isdigit(): return await m.answer('User not found.',reply_markup=board(False))
        pending=db.execute('SELECT username FROM pending_users WHERE lower(username)=?',(token.lower(),)).fetchone()
        if not pending: return await m.answer('User not found.',reply_markup=board(False))
        with db: db.execute('DELETE FROM pending_users WHERE lower(username)=?',(token.lower(),))
        clear(m.from_user.id)
        return await m.answer(f"Removed @{pending['username']} before they opened the bot.",reply_markup=menu_for('MANAGER'))
    with db:
        db.execute('UPDATE users SET active=0 WHERE telegram_id=?',(row['telegram_id'],))
        db.execute('DELETE FROM sessions WHERE actor=?',(row['telegram_id'],))
        db.execute('DELETE FROM pending_users WHERE lower(username)=?',(row['username'].lower(),))
    clear(m.from_user.id)
    await m.answer(f"Removed @{row['username']} ({row['telegram_id']}). Their past requests stay in history.",reply_markup=menu_for('MANAGER'))
@r.message(Command('adduser'))
async def adduser_cmd(m:Message):
    if not await allowed(m): return
    if not manager_only(m): return await m.answer('Manager only.',reply_markup=menu_for(role(m.from_user.id)))
    raw=m.text.strip()
    if raw.lower()=='add user' or raw.split()[0].split('@')[0].lower()=='/adduser' and len(raw.split())==1: return await prompt_add(m)
    await complete_add(m,raw.split()[1:])
@r.message(Command('removeuser'))
async def removeuser_cmd(m:Message):
    if not await allowed(m): return
    if not manager_only(m): return await m.answer('Manager only.',reply_markup=menu_for(role(m.from_user.id)))
    raw=m.text.strip()
    if raw.lower()=='remove user' or raw.split()[0].split('@')[0].lower()=='/removeuser' and len(raw.split())==1: return await prompt_remove(m)
    await complete_remove(m,raw.split()[1:])
@r.callback_query()
async def callback(c:CallbackQuery):
    bind(c.from_user); u=c.from_user.id; k=role(u)
    if not k or not c.message or c.message.chat.type!='private' or c.message.chat.id!=u: return await c.answer('Access denied',show_alert=True)
    try: a,i=c.data.split(':'); i=int(i)
    except (ValueError,AttributeError): return await c.answer('Invalid action')
    p=get(i)
    if not p: return await c.answer('Request not found')
    if a=='approve' and k=='BOSS' and p['status']=='PENDING':
        with db:
            changed=db.execute("UPDATE requests SET status='APPROVED' WHERE id=? AND status='PENDING'",(i,)).rowcount
            if changed: audit(i,u,'APPROVED')
        if not changed: return await c.answer('Already handled')
        await c.answer('Approved'); failed=await notify(get(i),[u,p['owner'],principal_id('MANAGER')])
        if failed: await c.message.answer('Some notifications failed. The manager can open To pay.',reply_markup=menu_for(k))
        return
    if a=='confirm' and k=='BOSS' and p['status']=='REVIEW':
        with db:
            changed=db.execute("UPDATE requests SET status='PAID' WHERE id=? AND status='REVIEW'",(i,)).rowcount
            if changed: audit(i,u,'CONFIRMED')
        if not changed: return await c.answer('Already handled')
        await c.answer('Confirmed'); failed=await notify(get(i),[u,p['owner'],principal_id('MANAGER')])
        if failed: await c.message.answer('Some notifications failed. The payment is confirmed.',reply_markup=menu_for(k))
        return
    permitted=(a in ('reject','message') and k=='BOSS' and p['status']=='PENDING') or (a=='reply' and u==p['owner'] and p['status']=='PENDING') or (a=='paid' and k=='MANAGER' and p['status'] in ('PENDING','APPROVED'))
    if not permitted: return await c.answer('Action unavailable',show_alert=True)
    prompts={'reject':('Enter the rejection reason.','Rejection reason'),'message':('Enter your message to the requester.','Message to requester'),'reply':('Enter your message to the approver.','Message to approver'),'paid':('Enter the transaction hash after verifying the transfer.','Transaction hash')}
    session(u,a,i); await c.answer(); await c.message.answer(f'Payment #{i}\n{prompts[a][0]}',reply_markup=entry_for(prompts[a][1]))
@r.message(F.text)
async def input_text(m:Message):
    if not await allowed(m): return
    u=m.from_user.id; k=role(u); t=m.text.strip()
    routes={'new request':request,'my requests':history,'history':history,'pending':history,'approved':history,'review':history,'to pay':history,'users':users_cmd,'add user':adduser_cmd,'remove user':removeuser_cmd,'cancel':cancel}
    if t.lower() in routes: return await routes[t.lower()](m)
    if t.startswith('/'): return await m.answer('Unknown command. Use the buttons below.',reply_markup=menu_for(k))
    s=db.execute('SELECT * FROM sessions WHERE actor=?',(u,)).fetchone()
    if not s: return await m.answer('Choose an action below.',reply_markup=menu_for(k))
    a,i=s['action'],s['request_id']
    if a=='adduser' and k=='MANAGER': return await complete_add(m,t.split(),in_session=True)
    if a=='removeuser' and k=='MANAGER': return await complete_remove(m,t.split(),in_session=True)
    if a=='request' and k=='USER':
        fields=[x.strip() for x in t.splitlines()]
        if len(fields)!=5 or any(not x or len(x)>500 for x in fields): return await m.answer('Provide five nonempty lines, each at most 500 characters.',reply_markup=entry_for('Address, amount, coin, network, reason'))
        address,amount,coin,network,reason=fields
        try:
            n=Decimal(amount)
            if not n.is_finite() or n<=0 or len(amount)>40 or 'e' in amount.lower(): raise ValueError()
        except (InvalidOperation,ValueError): return await m.answer('Enter a positive decimal amount without commas or exponent notation.',reply_markup=entry_for('Address, amount, coin, network, reason'))
        with db:
            i=db.execute('INSERT INTO requests(owner,address,amount,coin,network,reason) VALUES(?,?,?,?,?,?)',(u,address,amount,coin.upper(),network.upper(),reason)).lastrowid
            audit(i,u,'SUBMITTED'); clear(u)
        failed=await notify(get(i),[u,principal_id('BOSS'),principal_id('MANAGER')])
        await m.answer('Request saved. Someone was not notified. The approver can open Pending, and the manager can open To pay.' if failed else 'Request submitted. The approver and manager have been notified.',reply_markup=menu_for(k))
        return
    p=get(i)
    if not p: clear(u); return await m.answer('Request unavailable.',reply_markup=menu_for(k))
    if not t or len(t)>1000: return await m.answer('Enter 1–1000 characters.',reply_markup=entry_for('Enter your reply'))
    if a in ('message','reply') and p['status']=='PENDING' and ((a=='message' and k=='BOSS') or (a=='reply' and u==p['owner'])):
        target=p['owner'] if a=='message' else principal_id('BOSS')
        if not target: return await m.answer('The approver has not opened the bot yet, so this message cannot be delivered.',reply_markup=entry_for('Message to approver'))
        try: await bot.send_message(target,f"Payment #{i} | Message from @{username_of(u)}\n{t}",reply_markup=keys(p,target))
        except Exception: return await m.answer('Delivery failed. Try again, or use Cancel.',reply_markup=entry_for('Enter your reply'))
        with db: audit(i,u,'MESSAGE',t); clear(u)
        return await m.answer('Message delivered.',reply_markup=menu_for(k))
    if a=='reject' and k=='BOSS' and p['status']=='PENDING':
        with db:
            changed=db.execute("UPDATE requests SET status='REJECTED' WHERE id=? AND status='PENDING'",(i,)).rowcount
            if changed: audit(i,u,'REJECTED',t)
            clear(u)
        if changed:
            await notify(get(i),[u,p['owner']]);
            try: await bot.send_message(p['owner'],f'Payment #{i} rejection reason: {t}')
            except Exception: logging.exception('Rejection reason delivery failed')
        return await m.answer('Request rejected.' if changed else 'Already handled.',reply_markup=menu_for(k))
    if a=='paid' and k=='MANAGER' and p['status'] in ('PENDING','APPROVED'):
        if len(t)>200 or any(x.isspace() for x in t): return await m.answer('Enter a transaction hash without spaces.',reply_markup=entry_for('Transaction hash'))
        prior=p['status']; new_status='PAID' if prior=='APPROVED' else 'REVIEW'
        with db:
            changed=db.execute('UPDATE requests SET status=?,tx=? WHERE id=? AND status=?',(new_status,t,i,prior)).rowcount
            if changed: audit(i,u,'PAID' if new_status=='PAID' else 'PAID_AHEAD',t)
            clear(u)
        if changed: await notify(get(i),[u,p['owner'],principal_id('BOSS')])
        if not changed: note='Already handled.'
        elif new_status=='REVIEW': note='Marked as paid without approval. The approver can review it from Review.'
        else: note='Marked as paid.'
        return await m.answer(note,reply_markup=menu_for(k))
    clear(u); await m.answer('Action no longer available.',reply_markup=menu_for(k))
@r.message()
async def other(m:Message):
    if await allowed(m): await m.answer('Please send text, or use the buttons below.',reply_markup=menu_for(role(m.from_user.id)))
async def main():
    await dp.start_polling(bot,handle_as_tasks=False)
if __name__=='__main__': asyncio.run(main())
