"""Public-source wage reference import and optional CareerOneStop lookup. No salary scraping."""
import csv,io,os,json,urllib.request,urllib.parse,urllib.error
from decimal import Decimal,InvalidOperation
from datetime import datetime,timezone

def setup(db):
 db.executescript('''CREATE TABLE IF NOT EXISTS wage_references(
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_year TEXT NOT NULL, occupation_code TEXT NOT NULL,
 occupation_title TEXT NOT NULL, area TEXT NOT NULL, wage_type TEXT NOT NULL,
 p10 TEXT,p25 TEXT,median TEXT,p75 TEXT,p90 TEXT,mean TEXT, imported_at TEXT NOT NULL,
 UNIQUE(source,source_year,occupation_code,area,wage_type));''')

def val(x):
 if x is None or str(x).strip() in ('','*','**','#','N/A'):return None
 try:
  n=Decimal(str(x).replace(',','').replace('$','').strip())
  if not n.is_finite() or n<0:return None
  return str(n)
 except InvalidOperation:return None

def import_oews(db,text,year):
 if not isinstance(text,str) or len(text)>19000:raise ValueError('CSV batch must be under 19KB')
 if not isinstance(year,str) or not year.isdigit() or len(year)!=4:raise ValueError('Year required')
 reader=csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
 cols=set(reader.fieldnames or [])
 required={'OCC_CODE','OCC_TITLE','AREA_TITLE','A_MEDIAN','A_MEAN','A_PCT10','A_PCT25','A_PCT75','A_PCT90'}
 if not required.issubset(cols):raise ValueError('Expected BLS OEWS columns; use official all-data export')
 n=0
 for row in reader:
  code=row['OCC_CODE'].strip();area=row['AREA_TITLE'].strip();title=row['OCC_TITLE'].strip()
  if not code or not area or not title:continue
  wages=[val(row[k]) for k in ('A_PCT10','A_PCT25','A_MEDIAN','A_PCT75','A_PCT90','A_MEAN')]
  db.execute('''INSERT INTO wage_references(source,source_year,occupation_code,occupation_title,area,wage_type,p10,p25,median,p75,p90,mean,imported_at)
   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source,source_year,occupation_code,area,wage_type) DO UPDATE SET
   p10=excluded.p10,p25=excluded.p25,median=excluded.median,p75=excluded.p75,p90=excluded.p90,mean=excluded.mean,imported_at=excluded.imported_at''',
   ('BLS OEWS',year,code,title,area,'annual',*wages,datetime.now(timezone.utc).isoformat()))
  n+=1
 return n

def import_mwe(db,text,year):
 """Normalized export adapter, not an assumption about BLS original MWE file layout."""
 if not isinstance(text,str) or len(text)>19000:raise ValueError('CSV batch must be under 19KB')
 if not isinstance(year,str) or not year.isdigit() or len(year)!=4:raise ValueError('Year required')
 reader=csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
 required={'occupation_code','occupation_title','area','work_level','mean_hourly'}
 if not required.issubset(reader.fieldnames or []):raise ValueError('Normalized MWE columns required: '+','.join(sorted(required)))
 n=0
 for row in reader:
  code=row['occupation_code'].strip();title=row['occupation_title'].strip();area=row['area'].strip();level=row['work_level'].strip();mean=val(row['mean_hourly'])
  if not code or not title or not area or not level or mean is None:continue
  db.execute('''INSERT INTO wage_references(source,source_year,occupation_code,occupation_title,area,wage_type,mean,imported_at)
  VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(source,source_year,occupation_code,area,wage_type) DO UPDATE SET mean=excluded.mean,imported_at=excluded.imported_at''',
  ('BLS MWE',year,code,title,area,'hourly-level:'+level,mean,datetime.now(timezone.utc).isoformat()))
  n+=1
 return n

def careeronestop_lookup(keyword,location):
 """Opt-in external request. Credentials must be configured outside repository."""
 token=os.environ.get('CAREERONESTOP_TOKEN');userid=os.environ.get('CAREERONESTOP_USER_ID')
 if not token or not userid:raise ValueError('CareerOneStop integration not configured; set token and user ID locally')
 if not all(isinstance(x,str) and 1<=len(x)<=100 for x in (keyword,location)):raise ValueError('Valid occupation and location required')
 base='https://api.careeronestop.org/v1/comparesalaries/'+urllib.parse.quote(userid,safe='')+'/wage'
 url=base+'?'+urllib.parse.urlencode({'keyword':keyword,'location':location,'enableMetaData':'true'})
 req=urllib.request.Request(url,headers={'Authorization':'Bearer '+token,'Accept':'application/json'})
 try:
  with urllib.request.urlopen(req,timeout=8) as r:
   if r.status!=200:raise ValueError('Salary service unavailable')
   raw=r.read(250001)
   if len(raw)>250000:raise ValueError('Response too large')
   return json.loads(raw)
 except (urllib.error.URLError,TimeoutError,UnicodeError,json.JSONDecodeError) as exc:
  raise ValueError('CareerOneStop lookup failed; check credentials or service availability') from exc
