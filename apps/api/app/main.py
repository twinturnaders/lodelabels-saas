import os
import base64
import secrets
import asyncio
import traceback
from pathlib import Path

from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.websockets import WebSocket, WebSocketDisconnect
from sqlalchemy.orm import Session
from standardwebhooks import Webhook

from app.db import engine, get_db, Base
from app.config import settings

# Import ALL models BEFORE create_all so every table + FK is registered
from app.models.order import Order, Sale_Label, ShowCounter, BuyerNumber
from app.models.webhook_event import WebhookEvent
from app.models.print_job import PrintJob

# Create tables on startup (MVP speed — Alembic later)
Base.metadata.create_all(bind=engine)

app = FastAPI(title="LodeLabels API")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# --- Webhook secret: Whatnot gives hex; standardwebhooks wants base64 of raw bytes ---
secret_hex = settings.whatnot_webhook_secret.strip().strip('"\'')
if secret_hex.startswith("wn_wh_"):
    secret_hex = secret_hex[6:]
try:
    key_bytes = bytes.fromhex(secret_hex)
except ValueError:
    raise RuntimeError(
        f"WHATNOT_WEBHOOK_SECRET is not clean hex (length={len(secret_hex)}). "
        "Check .env for truncation, quotes, or an inline comment."
    )
wh = Webhook(base64.b64encode(key_bytes).decode())

# --- Dashboard auth (HTTP Basic; set DASHBOARD_PASSWORD in .env) ---
basic_auth = HTTPBasic(auto_error=False)

def require_dashboard_auth(credentials: HTTPBasicCredentials | None = Depends(basic_auth)):
    if not settings.dashboard_password:
        return "dev"  # no password set = open; set DASHBOARD_PASSWORD in .env!
    if credentials and secrets.compare_digest(credentials.password, settings.dashboard_password):
        return credentials.username
    raise HTTPException(status_code=401, detail="Unauthorized",
                        headers={"WWW-Authenticate": "Basic"})

# --- WebSocket connection manager ---
class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, WebSocket] = {}

    async def connect(self, seller_id: str, websocket: WebSocket):
        await websocket.accept()
        self.active_connections[seller_id] = websocket

    def disconnect(self, seller_id: str):
        if seller_id in self.active_connections:
            del self.active_connections[seller_id]

    async def send_print_job(self, seller_id: str, message: dict):
        if seller_id in self.active_connections:
            await self.active_connections[seller_id].send_json(message)
            print(f"📤 Sent print job to {seller_id}")
        else:
            print(f"⚠️ No agent connected for '{seller_id}'. "
                  f"Active: {list(self.active_connections.keys())}")

manager = ConnectionManager()

# --- Background tasks: keep references so they aren't garbage-collected ---
_bg_tasks: set[asyncio.Task] = set()

def spawn(coro):
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    return task

async def process_order_background(event_id: str):
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        from app.services.order_service import process_order_created
        process_order_created(event_id, db)
        print(f"✅ Order processed successfully for event {event_id}")
    except Exception as e:
        print(f"❌ Error processing order {event_id}: {e}")
        traceback.print_exc()
    finally:
        db.close()

# --- Whatnot webhook ---
@app.api_route("/webhooks/whatnot", methods=["GET", "POST"])
async def receive_whatnot_webhook(request: Request, db: Session = Depends(get_db)):
    if request.method == "GET":
        return {"status": "ok"}

    raw_body = await request.body()
    headers = {
        "webhook-id": request.headers.get("webhook-id"),
        "webhook-timestamp": request.headers.get("webhook-timestamp"),
        "webhook-signature": request.headers.get("webhook-signature"),
    }

    # ✅ Verification RE-ENABLED — verify() also returns the parsed payload
    try:
        payload = wh.verify(raw_body, headers)
    except Exception as e:
        print(f"❌ Webhook verification failed: {e}")
        raise HTTPException(status_code=400, detail="Invalid signature")

    webhook_id = headers["webhook-id"]
    topic = payload.get("type")
    seller_id = payload.get("seller_id")

    existing_event = db.query(WebhookEvent).filter(WebhookEvent.webhook_id == webhook_id).first()
    if existing_event:
        print(f"⚠️ Duplicate webhook ignored: {webhook_id}")
        return {"status": "duplicate_ignored"}

    new_event = WebhookEvent(
        id=f"evt_{webhook_id}",
        webhook_id=webhook_id,
        topic=topic,
        seller_id=seller_id,
        payload=payload,
    )
    db.add(new_event)
    db.commit()
    print(f"✅ Successfully stored {topic} for seller {seller_id}")

    if topic == "orders.created":
        spawn(process_order_background(new_event.id))

    return {"status": "success"}

# --- UI helpers ---
def job_rows(db: Session, limit: int = 50):
    q = (db.query(PrintJob, Sale_Label)
         .join(Sale_Label, PrintJob.label_id == Sale_Label.id)
         .order_by(PrintJob.created_at.desc())
         .limit(limit).all())
    return [{
        "id": pj.id, "status": pj.status, "label_id": sl.id,
        "item": sl.item_number, "buyer": sl.buyer_username,
        "buyer_no": sl.buyer_number, "created": pj.created_at,
    } for pj, sl in q]

# --- Pages ---
@app.get("/")
def landing(request: Request):
    return templates.TemplateResponse(request, "landing.html")

@app.get("/health")
def health_check():
    return {"status": "LodeLabels API is alive"}

@app.get("/dashboard")
def dashboard(request: Request, db: Session = Depends(get_db),
              user: str = Depends(require_dashboard_auth)):
    return templates.TemplateResponse(request, "dashboard.html", {"rows": job_rows(db)})

@app.get("/dashboard/rows")
def dashboard_rows(request: Request, db: Session = Depends(get_db),
                   user: str = Depends(require_dashboard_auth)):
    return templates.TemplateResponse(request, "_jobs_rows.html", {"rows": job_rows(db)})

@app.post("/jobs/{job_id}/reprint")
async def reprint_job(job_id: str, request: Request, db: Session = Depends(get_db),
                      user: str = Depends(require_dashboard_auth)):
    pj = db.get(PrintJob, job_id)
    if not pj:
        raise HTTPException(status_code=404, detail="Job not found")
    sl = db.get(Sale_Label, pj.label_id)
    if not sl:
        raise HTTPException(status_code=404, detail="Label for job not found")

    pj.status = "queued"
    db.commit()

    await manager.send_print_job(pj.seller_id, {
        "type": "print_job",
        "job_id": pj.id,
        "label_id": sl.id,
        "image_url": f"https://lodelabels.org/labels/{sl.id}/file",
        "username": sl.buyer_username,
        "item_number": sl.item_number,
    })

    row = {"id": pj.id, "status": pj.status, "label_id": sl.id, "item": sl.item_number,
           "buyer": sl.buyer_username, "buyer_no": sl.buyer_number, "created": pj.created_at}
    return templates.TemplateResponse(request, "_job_row.html", {"row": row})

# --- Label file (kept open — the agent fetches this without auth) ---
@app.get("/labels/{label_id}/file")
async def get_label_file(label_id: str, db: Session = Depends(get_db)):
    sale_label = db.query(Sale_Label).filter(Sale_Label.id == label_id).first()
    if not sale_label or not os.path.exists(sale_label.file_path):
        raise HTTPException(status_code=404, detail="Label not found")
    return FileResponse(sale_label.file_path, media_type="image/png")

# --- Agent WebSocket ---
@app.websocket("/agent/ws/{seller_id}")
async def websocket_endpoint(websocket: WebSocket, seller_id: str):
    await manager.connect(seller_id, websocket)
    print(f"🔌 Agent connected for seller: {seller_id}")
    try:
        while True:
            data = await websocket.receive_text()
            print(f"📨 Received from agent: {data}")
    except WebSocketDisconnect:
        manager.disconnect(seller_id)
        print(f"❌ Agent disconnected for seller: {seller_id}")