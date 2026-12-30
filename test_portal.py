import tempfile, os, secrets, io, zipfile
from fastapi.testclient import TestClient

folder=tempfile.TemporaryDirectory()
os.environ["CCT_DATA"]=folder.name
p=secrets.token_urlsafe()
os.environ["CCT_PASSWORD"]=p
from app import app
a=TestClient(app,headers={"x-cct":"1"})
b=TestClient(app,headers={"x-cct":"1"})

def post(path,**data):
    response=a.post("/"+path,data=data)
    assert response.is_success,response.text
    return response.json()

def load(mode,version,rows,**opts):
    data=dict(mode=mode,version=version,di=1,ri=2,preview=0)
    data.update(opts)
    return a.post("/load",data=data,files={"file":("demo.csv","ID;Número;Ruta;Extra\n"+rows)})

def test_portal():
    assert a.get("/state").status_code==401
    post("login",u="admin",p=p)
    base='1;0012345678;"MED; A";x\n2;0012345678;B;x\n2;0012345678;B;x\n'
    preview=load("replace",0,base,preview=1).json()
    assert (preview['di'],preview['ri'])==(1,2)
    v=load("replace",0,base).json()
    assert v["dup"]==1 and v["total"]==1
    post("activate",v=v["v"],version=0)
    assert load("replace",1,"1;123;A;x").status_code==400
    j=load("check",1,base+"3;123;A;x\n4;+52 5500000000;B;x",clean=1).json()
    assert len(a.get(f"/report?j={j}&f=Multirruta").json())==4
    assert a.get("/state").json()["jobs"][0][3:7]==[2,1,1,1]
    for fmt in ["xlsx","zip"]:
        assert zipfile.ZipFile(io.BytesIO(a.get(f"/batch?ids={j}&fmt={fmt}").content)).testzip() is None
    for mode,count in [("add",3),("update",1)]:
        draft=load(mode,1,"1;0012345678;C;x").json()
        assert draft["changed"]==1
        post("activate",v=draft["v"],version=1)
        assert len(a.get("/lookup?d=0012345678").json())==count
        post("activate",v=1,version=draft["v"])
    post("user",u="analista",p=p)
    assert b.post("/login",data={"u":"analista","p":p}).is_success
    assert b.post("/activate",data={"v":1,"version":1}).status_code==403
    assert b.get(f"/report?j={j}").status_code==403
    assert b.get("/report?j=0&fmt=csv").status_code==403

if __name__=="__main__":
    test_portal()
    print("OK")
