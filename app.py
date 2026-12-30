import csv, io, os, re, secrets, sqlite3, time, unicodedata, zipfile
from pathlib import Path
from contextlib import closing
from hashlib import scrypt
from fastapi import FastAPI, Request, HTTPException, UploadFile, Form
from fastapi.responses import FileResponse, Response, StreamingResponse
import xlsxwriter

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
home = Path(os.getenv("CCT_DATA", Path.home()/".cct"))
home.mkdir(mode=0o700, parents=True, exist_ok=True)

def db():
    return sqlite3.connect(home/"portal.db", timeout=60)

def check(ok, msg="Acceso denegado", status=400):
    if not ok:
        raise HTTPException(status, msg)

def password(p, salt):
    return scrypt(p.encode(), salt=salt, n=32768, r=8, p=3, maxmem=67108864)

def account(c, user, p, admin):
    check(re.fullmatch(r'[a-zA-Z0-9_.-]{2,40}', user) and len(p)>=12,
          "Usuario de 2 a 40 caracteres y contraseña de al menos 12.")
    salt = os.urandom(16)
    c.execute("insert or replace into users values(?,?,?,?)",(user,salt,password(p,salt),admin))
    c.execute("delete from sessions where u=?", (user,))

with closing(db()) as c, c:
    c.executescript("""
    pragma journal_mode=WAL;
    create table if not exists users(u primary key,s,h,admin);
    create table if not exists sessions(token primary key,u,expires);
    create table if not exists log(t default current_timestamp,u,event);
    create table if not exists versions(id integer primary key autoincrement,u,name,t default current_timestamp,state,parent,n,r);
    create table if not exists routes(v,d,r,primary key(v,d,r)) without rowid;
    create table if not exists jobs(id integer primary key,u,name,t default current_timestamp,v,n,m,bad,dup);
    create table if not exists results(j,d,a,b,status);
    create index if not exists byjob on results(j,status);
    """)
    if not c.execute("select 1 from users").fetchone():
        account(c,"admin",os.environ["CCT_PASSWORD"],1)

def audit(c,u,msg):
    c.execute("insert into log(u,event) values(?,?)",(u,msg))

@app.middleware("http")
async def protect(req: Request, call_next):
    if req.method=="POST" and req.headers.get("x-cct")!="1":
        return Response(status_code=403)
    if req.url.path not in ("/","/login"):
        with closing(db()) as c:
            row=c.execute("select u,admin from sessions join users using(u) where token=? and expires>?",
                          (req.cookies.get("sid"),time.time())).fetchone()
            if not row:
                return Response('{"detail":"Inicia sesión"}',401)
            req.state.user,req.state.admin=row
    res=await call_next(req)
    res.headers["Cache-Control"]="no-store"
    res.headers["X-Frame-Options"]="DENY"
    res.headers["X-Content-Type-Options"]="nosniff"
    return res

@app.get("/")
def index():
    return FileResponse(Path(__file__).with_name("index.html"))

@app.post("/login")
def login(req:Request,u:str=Form(),p:str=Form()):
    with closing(db()) as c,c:
        row=c.execute("select s,h from users where u=?",(u,)).fetchone()
        digest=password(p,row[0] if row else bytes(16))
        check(row and secrets.compare_digest(digest,row[1]),"Credenciales incorrectas",403)
        token=secrets.token_urlsafe(32)
        c.execute("delete from sessions where expires<=?",(time.time(),))
        c.execute("insert into sessions values(?,?,?)",(token,u,time.time()+28800))
        audit(c,u,"Inicio de sesión")
        res=Response("true")
        res.set_cookie("sid",token,httponly=True,secure=req.url.scheme=="https",samesite="strict")
        return res

@app.post("/logout")
def logout(req:Request):
    with closing(db()) as c,c:
        c.execute("delete from sessions where token=?",(req.cookies["sid"],))

@app.post("/user")
def user(req:Request,u:str=Form(),p:str=Form(""),remove:int=Form(0)):
    check(req.state.admin and u!="admin",status=403)
    with closing(db()) as c,c:
        if remove:
            c.execute("update jobs set u=? where u=?",("Baja:"+u+":"+secrets.token_hex(4),u))
            c.execute("delete from users where u=?",(u,))
            c.execute("delete from sessions where u=?",(u,))
        else:
            account(c,u,p,0)
        audit(c,req.state.user,("Baja " if remove else "Alta o cambio de contraseña ")+u)

def active(c):
    return c.execute("select id from versions where state='active'").fetchone() or (0,)

@app.get("/state")
def state(req:Request):
    u,admin=req.state.user,req.state.admin
    with closing(db()) as c:
        return dict(u=u,admin=admin,base=c.execute("select id,name,t,n,r from versions where state='active'").fetchone(),
            jobs=c.execute("select id,name,v,n,m,bad,dup,t,u from jobs where u=? or ? order by id desc limit 100",(u,admin)).fetchall(),
            versions=c.execute("select id,name,n,r,t,u,state from versions where state!='draft' order by id desc").fetchall() if admin else [],
            users=c.execute("select u from users where admin=0").fetchall() if admin else [],
            log=c.execute("select * from log order by rowid desc limit 100").fetchall() if admin else [])

@app.get("/lookup")
def lookup(req:Request,d:str):
    check(re.fullmatch('[0-9]{10}',d),"Se requieren 10 dígitos.")
    with closing(db()) as c,c:
        audit(c,req.state.user,"Consulta individual")
        return c.execute("select r from routes where v=? and d=?",(*active(c),d)).fetchall()

def norm(s):
    return re.sub('[^A-Z0-9]','',unicodedata.normalize("NFD",s.upper()))

dids="DID DIDS NUMERO NUMEROS NUMERACION NUMERACIONES TELEFONO TELEFONOS NUMBER PHONE DN NUMERODESTINO DIDNUMBER NUMERODID NUMEROTELEFONICO".split()
paths="RUTA ROUTE CLIENTE NOMBRECLIENTE CLIENTERUTA CAMPANA CUSTOMER CUSTOMERNAME ROUTING ROUTENAME DESTINO TRONCAL".split()

@app.post("/load")
def load(req:Request,file:UploadFile,mode:str=Form("check"),preview:int=Form(1),
         di:int=Form(-1),ri:int=Form(-1),header:int=Form(1),clean:int=Form(0),
         sep:str=Form("auto"),enc:str=Form("auto"),version:int=Form(0)):
    u=req.state.user
    master=mode!="check"
    check(not master or (req.state.admin and mode in ("replace","add","update")),status=403)
    check(file.size and file.size<=250*1024**2,"CSV vacío o mayor a 250 MiB.")
    check(enc in ("utf-8-sig","cp1252","auto") and sep in ("auto",",",";","|","\t"),"Formato inválido")
    raw=file.file
    if enc=="auto":
        enc="utf-8-sig"
        try:
            for line in raw:
                line.decode(enc)
        except UnicodeError:
            enc="cp1252"
        raw.seek(0)
    stream=io.TextIOWrapper(raw,encoding=enc,newline="")
    try:
        if sep=="auto":
            sample=stream.read(32768)
            stream.seek(0)
            try:
                sep=csv.Sniffer().sniff(sample,delimiters=",;|\t").delimiter
            except csv.Error:
                sep=max(",;|\t",key=sample.splitlines()[0].count) if sample else ","
        reader=csv.reader(stream,delimiter=sep,strict=True)
        first=next(reader,[])
        check(first,"Primera fila vacía.")
        if preview:
            from itertools import islice
            names=first if header else [f"Columna {i+1}" for i in range(len(first))]
            def pick(keys):
                hits=[i for i,x in enumerate(names) if norm(x) in keys]
                return hits[0] if len(hits)==1 and norm(names[hits[0]]) not in ("DESTINO","TRONCAL","ROUTING") else -1
            return dict(names=names,di=pick(dids),ri=pick(paths),rows=list(islice(reader,10)) if header else [first]+list(islice(reader,9)),sep=sep,enc=enc)
        check(0<=di<len(first) and -1<=ri<len(first) and ri!=di and (not master or ri>=0),"Revisa las columnas DID y ruta.")
        if not header:
            stream.seek(0)
            reader=csv.reader(stream,delimiter=sep,strict=True)
        with closing(db()) as c,c:
            c.execute("create temp table incoming(d,r,primary key(d,r)) without rowid")
            c.execute("create temp table issues(d,a,b,status)")
            bad=dup=0
            for row in reader:
                if not any(x.strip() for x in row):
                    continue
                d=row[di].strip() if di<len(row) else ""
                r=row[ri].strip() if 0<=ri<len(row) else ""
                if clean:
                    d=re.sub(r'[ ()-]','',d)
                    d=re.sub(r'^\+?52(?=[0-9]{10}$)','',d)
                if len(row)!=len(first) or not re.fullmatch('[0-9]{10}',d) or (master and not r):
                    bad+=1
                    if master:
                        raise HTTPException(400,f"Base inválida en línea {reader.line_num}. Verifica DID, ruta y cantidad de campos.")
                    c.execute("insert into issues values(?,?,?,'Inválido')",(d,r,str(reader.line_num)))
                elif not c.execute("insert or ignore into incoming values(?,?)",(d,r)).rowcount:
                    dup+=1
                    c.execute("insert into issues values(?,?,?,'Duplicado')",(d,r,str(reader.line_num)))
            name=(file.filename or "archivo")[:150]
            c.commit()
            c.execute("begin immediate")
            old=active(c)[0]
            check(version==old,"Cambió la base activa. Recarga la página.")
            n=c.execute("select count(distinct d) from incoming").fetchone()[0]
            if master:
                check(n,"No hay DIDs válidos.")
                c.execute("delete from routes where v in (select id from versions where state='draft' and u=?)",(u,))
                c.execute("delete from versions where state='draft' and u=?",(u,))
                v=c.execute("insert into versions(u,name,state,parent) values(?,?,'draft',?)",(u,name,old)).lastrowid
                c.execute("insert into routes select ?,d,r from incoming",(v,))
                if mode!="replace":
                    extra=" and not exists(select 1 from incoming where incoming.d=routes.d)" if mode=="update" else ""
                    c.execute("insert or ignore into routes select ?,d,r from routes where v=?"+extra,(v,old))
                total,routes=c.execute("select count(distinct d),count(distinct r) from routes where v=?",(v,)).fetchone()
                c.execute("update versions set n=?,r=? where id=?",(total,routes,v))
                def diff(x,y,fields):
                    return c.execute(f"select count(distinct d) from (select {fields} from routes where v=? except select {fields} from routes where v=?)",(x,y)).fetchone()[0]
                new=diff(v,old,"d")
                gone=diff(old,v,"d")
                changed=c.execute("""select count(*) from (
                    select d from (select d,r from routes where v=? except select d,r from routes where v=?)
                    union select d from (select d,r from routes where v=? except select d,r from routes where v=?))""",(v,old,old,v)).fetchone()[0]-new-gone
                audit(c,u,f"Borrador V{v} · {mode}")
                return dict(v=v,total=total,new=new,gone=gone,changed=changed,same=total-new-changed,dup=dup)
            check(old,"Primero carga una base CCT.")
            j=c.execute("insert into jobs(u,name,v,n,bad,dup) values(?,?,?,?,?,?)",(u,name,old,n,bad,dup)).lastrowid
            c.execute("""insert into results select ?,i.d,i.r,coalesce(b.r,''),case
                when b.r is null then 'Sin coincidencia' when i.r='' then 'Sin ruta indicada'
                when i.r=b.r then 'Misma ruta' else 'Ruta diferente' end
                from incoming i left join routes b on b.v=? and b.d=i.d""",(j,old))
            m=c.execute("select count(distinct d) from results where j=? and b!=''",(j,)).fetchone()[0]
            c.execute("update jobs set m=? where id=?",(m,j))
            c.execute("insert into results select ?,* from issues",(j,))
            audit(c,u,f"Validación #{j} · V{old}")
            return j
    except (csv.Error,UnicodeError):
        raise HTTPException(400,"CSV ilegible. Verifica comillas, codificación y separador.")
    finally:
        stream.detach()

@app.post("/activate")
def activate(req:Request,v:int=Form(),version:int=Form()):
    check(req.state.admin,status=403)
    with closing(db()) as c,c:
        c.execute("begin immediate")
        check(active(c)[0]==version,"La base cambió. Recarga la página.")
        c.execute("update versions set state='archive' where state='active'")
        check(c.execute("update versions set state='active' where id=? and (state='archive' or (parent=? and u=?))",(v,version,req.state.user)).rowcount,"Versión caducada")
        audit(c,req.state.user,f"Activación V{v}")

def query(c,req,j,f,q):
    if j==0:
        check(req.state.admin,status=403)
        return ("select d,r from routes where v=?",active(c),["DID","RUTA"])
    row=c.execute("select u,v from jobs where id=?",(j,)).fetchone()
    check(row and (req.state.admin or row[0]==req.state.user),status=403)
    sql="select d,a,case when status in ('Inválido','Duplicado') then '' else b end,status,case when status in ('Inválido','Duplicado') then b else '' end from results where j=?"
    args=[j]
    if f=="Coincidencias":
        sql+=" and status in ('Misma ruta','Ruta diferente','Sin ruta indicada')"
    elif f=="Multirruta":
        sql+=" and d in (select d from routes where v=? group by d having count(*)>1) and status not in ('Inválido','Duplicado')"
        args.append(row[1])
    elif f:
        sql+=" and status=?"
        args.append(f)
    if q:
        sql+=" and (instr(d,?) or instr(a,?) or instr(b,?))"
        args.extend([q]*3)
    return sql,args,["DID","CLIENTE_RUTA_VALIDACION","CLIENTE_RUTA_CCT","ESTADO","LINEA_ORIGEN_ERROR"]

def csvdata(c,sql,args,head):
    buf=io.StringIO()
    writer=csv.writer(buf)
    buf.write("\ufeff")
    writer.writerow(head)
    for row in c.execute(sql,args):
        writer.writerow(["'"+s if s.lstrip().startswith(("=","+","-","@")) else s for s in row])
        if buf.tell()>65536:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue()

@app.get("/report")
def report(req:Request,j:int,f:str="",q:str="",offset:int=0,fmt:str=""):
    with closing(db()) as c:
        sql,args,head=query(c,req,j,f,q)
        if not fmt:
            return c.execute(sql+" order by rowid limit 51 offset ?",[*args,offset]).fetchall() if j else []
    def generate():
        with closing(db()) as conn:
            yield from csvdata(conn,sql,args,head)
    return StreamingResponse(generate(),media_type="text/csv",headers={"Content-Disposition":f"attachment; filename=CCT_{j}.csv"})

@app.get("/batch")
def batch(req:Request,ids:str,fmt:str):
    from tempfile import TemporaryFile
    jobs=list(dict.fromkeys(int(x) for x in ids.split(",") if x.isdecimal()))
    check(0<len(jobs)<=100 and fmt in ("zip","xlsx"),"Selecciona reportes")
    tmp=TemporaryFile()
    with closing(db()) as c:
        queries=[(j,*query(c,req,j,"","")) for j in jobs]
        if fmt=="zip":
            with zipfile.ZipFile(tmp,"w",zipfile.ZIP_DEFLATED) as z:
                for j,sql,args,head in queries:
                    with z.open(f"CCT_{j}.csv","w",force_zip64=True) as out:
                        for chunk in csvdata(c,sql,args,head):
                            out.write(chunk.encode())
        else:
            with xlsxwriter.Workbook(tmp,{"constant_memory":True,"strings_to_formulas":False,"strings_to_urls":False}) as book:
                for j,sql,args,head in queries:
                    for i,row in enumerate(c.execute(sql,args)):
                        if i%1048575==0:
                            sheet=book.add_worksheet(f"CCT_{j}_{i//1048575+1}")
                            sheet.write_row(0,0,head)
                            sheet.freeze_panes(1,0)
                            sheet.set_column(0,4,28)
                        sheet.write_row(i%1048575+1,0,row)
    def chunks():
        with tmp:
            tmp.seek(0)
            yield from iter(lambda:tmp.read(65536),b"")
    return StreamingResponse(chunks(),headers={"Content-Disposition":f"attachment; filename=Reportes.{fmt}"})
