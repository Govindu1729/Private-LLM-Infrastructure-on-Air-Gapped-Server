import asyncio, hmac, json, os, re, subprocess
from pathlib import Path
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()
HERE = Path(__file__).resolve().parent
TOKEN_FILE = HERE / ".exec_token"
ROOT = HERE / "uploads" / "ws"
MAX_BYTES = 60 * 1024 * 1024
PY = os.environ.get("SANDBOX_PY", "/data/govindu.srimaan/summer-project/vllm-env/bin/python")
OK_EXT = {".csv", ".tsv", ".xlsx", ".xlsm", ".xls", ".pdf"}


def authed(request: Request) -> bool:
    try:
        real = TOKEN_FILE.read_text().strip()
    except Exception:
        return False
    given = request.headers.get("x-flair-token", "")
    return bool(real) and hmac.compare_digest(given.encode("utf-8"), real.encode("utf-8"))


def safe_name(name: str) -> str:
    n = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).name).strip("._")
    return n or "file"


PROFILE = r"""
import sys, os, json
p = sys.argv[1]
ext = os.path.splitext(p)[1].lower()
name = os.path.basename(p)
def cut(s, n):
    s = str(s)
    return s if len(s) <= n else s[:n] + ' ...'
def frame_info(df, label):
    lines = [f'{label}: {df.shape[0]} rows x {df.shape[1]} columns']
    cols = []
    for c in list(df.columns)[:40]:
        cols.append(f'{cut(c, 40)} ({df[c].dtype}, nulls={int(df[c].isna().sum())})')
    lines.append('columns: ' + '; '.join(cols) + (' ...' if df.shape[1] > 40 else ''))
    lines.append('head:\n' + df.head(5).to_string(max_cols=12, max_colwidth=24))
    try:
        d = df.describe().T.round(3).head(12)
        if len(d):
            lines.append('numeric summary:\n' + d.to_string())
    except Exception:
        pass
    return '\n'.join(lines)
def run():
    if ext in ('.csv', '.tsv'):
        import pandas as pd
        head = open(p, 'rb').read(8192).decode('utf-8', 'replace')
        first = head.split('\n', 1)[0]
        sep = '\t' if ext == '.tsv' else max([',', ';', '\t', '|'], key=lambda c: first.count(c))
        df = pd.read_csv(p, sep=sep, encoding_errors='replace', low_memory=False)
        return ('csv', frame_info(df, name) + f'\nread with: pd.read_csv(path, sep={sep!r})')
    if ext in ('.xlsx', '.xlsm', '.xls'):
        import pandas as pd
        x = pd.ExcelFile(p)
        parts = [f'workbook {name}: {len(x.sheet_names)} sheet(s): ' + ', '.join(map(str, x.sheet_names[:20]))]
        for sh in x.sheet_names[:6]:
            parts.append(frame_info(x.parse(sh), f'sheet {sh!r}'))
        parts.append('read with: pd.read_excel(path, sheet_name="<sheet>")')
        return ('excel', '\n\n'.join(parts))
    if ext == '.pdf':
        pages = None
        try:
            import pypdf
            pages = [(pg.extract_text() or '') for pg in pypdf.PdfReader(p).pages]
        except ImportError:
            pass
        if pages is None:
            try:
                import fitz
                pages = [pg.get_text() for pg in fitz.open(p)]
            except ImportError:
                pass
        if pages is None:
            raise ImportError('no PDF library (pypdf or PyMuPDF) in the sandbox python')
        txt = '\n'.join(f'=== page {i+1} ===\n{t}' for i, t in enumerate(pages))
        open(p + '.txt', 'w', encoding='utf-8').write(txt)
        n = sum(len(t) for t in pages)
        s = f'PDF {name}: {len(pages)} pages, {n} characters of extractable text.'
        if n < 20:
            s += ' Almost no text layer: probably a scanned PDF.'
        s += f'\nFull extracted text (page-marked) is at {p}.txt: read it with open(path + ".txt").read(). Start of text:\n' + cut(txt, 1200)
        return ('pdf', s)
    raise ValueError('unsupported type ' + ext)
try:
    kind, summary = run()
    print(json.dumps({'ok': True, 'kind': kind, 'summary': summary}))
except Exception as e:
    print(json.dumps({'ok': False, 'error': type(e).__name__ + ': ' + str(e)[:300]}))
"""


def profile(path: Path):
    env = {**os.environ, "OMP_NUM_THREADS": "2", "CUDA_VISIBLE_DEVICES": ""}
    try:
        r = subprocess.run([PY, "-c", PROFILE, str(path)], capture_output=True, text=True, timeout=60, env=env)
        lines = [l for l in r.stdout.splitlines() if l.strip()]
        return json.loads(lines[-1]) if lines else {"ok": False, "error": (r.stderr or "no output")[-300:]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@router.put("/api/files/{name}")
async def put_file(name: str, request: Request):
    if not authed(request):
        return JSONResponse({"detail": "bad or missing exec token"}, status_code=401)
    safe = safe_name(name)
    ext = Path(safe).suffix.lower()
    if ext not in OK_EXT:
        return JSONResponse({"ok": False, "error": f"unsupported type {ext or '(none)'}; use csv, tsv, xlsx, xls or pdf"}, status_code=400)
    cl = request.headers.get("content-length", "")
    if cl.isdigit() and int(cl) > MAX_BYTES:
        return JSONResponse({"ok": False, "error": "file over 60 MB"}, status_code=413)
    data = await request.body()
    if not data or len(data) > MAX_BYTES:
        return JSONResponse({"ok": False, "error": "empty or over 60 MB"}, status_code=400)
    ROOT.mkdir(parents=True, exist_ok=True)
    path = ROOT / safe
    path.write_bytes(data)
    prof = await asyncio.to_thread(profile, path)
    kind = prof.get("kind") or {".csv": "csv", ".tsv": "csv", ".pdf": "pdf"}.get(ext, "excel")
    if prof.get("ok"):
        summary, warn = prof.get("summary", ""), ""
    else:
        warn = prof.get("error", "profile failed")
        summary = f"(automatic profile unavailable: {warn}). Inspect the file yourself in code."
    return {"ok": True, "name": safe, "path": str(path), "size": len(data), "kind": kind,
            "summary": summary[:6000], "warn": warn}


@router.delete("/api/files/{name}")
async def del_file(name: str, request: Request):
    if not authed(request):
        return JSONResponse({"detail": "bad or missing exec token"}, status_code=401)
    safe = safe_name(name)
    for p in (ROOT / safe, ROOT / (safe + ".txt")):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    return {"ok": True}
