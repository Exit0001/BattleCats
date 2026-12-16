# main.py - FastAPI server สำหรับ BCSFE order system
import sys
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')


from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Query, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response
import os
import httpx
import asyncio
import shutil
from pathlib import Path
from datetime import datetime, timedelta, date, timezone as _tz
_BASE_DIR = Path(__file__).parent
import re as _re
import time
import gzip
import hashlib

# ── Cat unlock price table ─────────────────────────────────────────
_CAT_UNLOCK_PRICE = {"N": 5, "EX": 15, "RR": 20, "SR": 25, "UR": 39, "LR": 79}

def _load_cat_tiers() -> dict:
    try:
        text = (_BASE_DIR / "assets" / "characters_data.js").read_text(encoding="utf-8")
        m = _re.search(r'var catsData\s*=\s*\[(.*?)\];', text, _re.DOTALL)
        if not m:
            return {}
        return {int(i): t for i, t in _re.findall(r'\[(\d+),"(\w+)","[^"]*"\]', m.group(1))}
    except Exception:
        return {}

_CAT_TIER = _load_cat_tiers()
_CAT_TIER_MTIME = 0.0

def _cat_tiers() -> dict:
    """อ่าน tier ใหม่อัตโนมัติเมื่อ characters_data.js ถูกแก้ (ไม่ต้อง restart)
    เดิมอ่านครั้งเดียวตอนเปิดเซิร์ฟเวอร์ -> เพิ่มตัวใหม่แล้วไม่ restart = ตัวใหม่ถูกคิด ฿20 ทุกตัว
    (เคสจริง 3-6 ต.ค. 2026: UR #872-874 ควร ฿39 แต่คิด ฿20)"""
    global _CAT_TIER, _CAT_TIER_MTIME
    try:
        mt = (_BASE_DIR / "assets" / "characters_data.js").stat().st_mtime
        if mt != _CAT_TIER_MTIME:
            fresh = _load_cat_tiers()
            if fresh:
                _CAT_TIER, _CAT_TIER_MTIME = fresh, mt
    except Exception:
        pass
    return _CAT_TIER

def _calc_cat_unlock_total(cat_ids: list) -> int:
    tiers = _cat_tiers()
    return sum(promo_price(_CAT_UNLOCK_PRICE.get(tiers.get(cid, ""), 20)) for cid in (cat_ids or []))
    # return sum(_CAT_UNLOCK_PRICE.get(tiers.get(cid, ""), 20) for cid in (cat_ids or []))
    # return sum(_CAT_UNLOCK_PRICE.get(_CAT_TIER.get(cid, ""), 20) for cid in (cat_ids or []))

# ── Stage price table (server-side, matches stages.html) ──────────
_STAGE_STORY_PRICES    = {"clear": 30, "treasure": 40, "zombie": 40}
_STAGE_LEGEND_PRICES   = {
    "sol": {1: 30, 2: 50, 3: 70, 4: 100},
    "ul":  {1: 30, 2: 50, 3: 70, 4: 100},
    "zl":  {1: 40, 2: 80},
}
_STAGE_AKU_UNLOCK   = 40
_STAGE_AKU_CHAPTERS = 100
_STAGE_EVENT_PRICE  = 30  # ฿ ต่อ 1 map (Normal Event Stage)

def _story_group_count(chapters: list) -> int:
    groups = set()
    for ch in chapters:
        if 1 <= ch <= 3:   groups.add("eoc")
        elif 4 <= ch <= 6: groups.add("itf")
        elif 7 <= ch <= 9: groups.add("cotc")
    return len(groups)

def _calc_stages_price(cfg) -> int:
    # ลดโปรทีละรายการ (ตรงกับ 1 แถวในตะกร้า) แล้วค่อยรวม — ให้ยอดตรงกับหน้าเว็บ
    pp = promo_price
    total  = _story_group_count(cfg.story_chapters)    * pp(_STAGE_STORY_PRICES["clear"])
    total += _story_group_count(cfg.treasure_chapters) * pp(_STAGE_STORY_PRICES["treasure"])
    total += _story_group_count(cfg.zombie_chapters)   * pp(_STAGE_STORY_PRICES["zombie"])
    for lt in cfg.legend_types:
        crown = cfg.legend_crowns.get(lt, cfg.max_crown)
        total += pp(_STAGE_LEGEND_PRICES.get(lt, {}).get(crown, 0))
    if cfg.aku_unlock:   total += pp(_STAGE_AKU_UNLOCK)
    if cfg.aku_chapters: total += pp(_STAGE_AKU_CHAPTERS)
    total += len(cfg.event_stage_ids) * pp(_STAGE_EVENT_PRICE)
    return total
    # total  = _story_group_count(cfg.story_chapters)    * _STAGE_STORY_PRICES["clear"]
    # total += _story_group_count(cfg.treasure_chapters) * _STAGE_STORY_PRICES["treasure"]
    # total += _story_group_count(cfg.zombie_chapters)   * _STAGE_STORY_PRICES["zombie"]
    # for lt in cfg.legend_types:
    #     crown = cfg.legend_crowns.get(lt, cfg.max_crown)
    #     total += _STAGE_LEGEND_PRICES.get(lt, {}).get(crown, 0)
    # if cfg.aku_unlock:   total += _STAGE_AKU_UNLOCK
    # if cfg.aku_chapters: total += _STAGE_AKU_CHAPTERS
    # total += len(cfg.event_stage_ids) * _STAGE_EVENT_PRICE
    # return total

from models import OrderRequest, OrderResponse, ItemSummary, ItemRequest, TestBCSFERequest, UnlockCharactersRequest, RetryRequest, UnlockPaymentRequest, AllCatsRequest, VoucherRedeemRequest, DupeSaveRequest, CheckIDRequest, LoyaltyRedeemRequest, CodeShopBuyRequest, AdminProductRequest, AdminToggleRequest, AdminEditProductRequest, AdminStockRequest, ClearStoryChaptersRequest, ClearStoryAllRequest, ResetStoryChaptersRequest, ResetStoryAllRequest, SetTreasureChaptersRequest, SetTreasureAllRequest, ClearOutbreakChaptersRequest, ClearOutbreakAllRequest, AkuRequest, ClearLegendsRequest, StagesPaymentRequest, WalletTopupRequest, WalletVoucherRequest, WalletPayRequest, CRBuyRequest, CRAdminProductRequest, CRAdminEditProductRequest, CRAdminStockRequest, UnbanRequest, RemoveCheetahUnbanRequest
from runner import BCSFERunner
from config import ITEM_MAP, AMOUNT_OPTIONS, COUNTRIES
from payment import (
    SUPABASE_URL,
    SUPABASE_KEY,
    ITEM_PRICE,
    promo_price,
    promo_info,
    TRUEMONEY_ID,
    create_order as create_payment_order,
    create_unlock_order,
    create_all_package_order,
    get_order,
    is_order_expired,
    update_order_status,
    verify_slip,
    redeem_truemoney_voucher,
    mark_slip_used,
    get_user_loyalty,
    increment_loyalty_redeemed,
    add_loyalty_redeemed_tier,
    # add_loyalty_redeemed_cycles,  # deprecated → ใช้ add_loyalty_redeemed_tier แทน
    save_loyalty_redemption,
    get_loyalty_redemptions,
    get_loyalty_redemption_by_id,
    update_loyalty_redemption_tc,
    verify_loyalty_session,
    verify_admin_session,
    get_code_products,
    get_all_code_products,
    get_code_product,
    get_available_stock,
    reserve_stock,
    mark_stock_sold,
    release_stock,
    get_stock_by_order,
    add_code_product,
    update_code_product,
    toggle_code_product,
    get_monthly_revenue,
    get_daily_revenue,
    delete_code_product,
    add_code_stock,
    delete_code_stock,
    get_product_stock,
    create_stages_order,
    create_code_shop_order,
    get_user_code_purchases,
    get_wallet_balance,
    credit_wallet,
    deduct_wallet,
    create_topup_order,
    redeem_angpao_for_wallet,
    get_cr_products,
    get_all_cr_products,
    get_cr_product,
    get_available_cr_stock,
    get_available_cr_stock_bulk,
    reserve_cr_stock,
    reserve_cr_stock_bulk,
    mark_cr_stock_sold,
    mark_cr_stock_sold_bulk,
    release_cr_stock,
    release_cr_stock_bulk,
    get_cr_stock_by_order,
    get_cr_stocks_by_order,
    get_cr_order,
    update_cr_order_status,
    create_cr_order,
    get_user_cr_purchases,
    add_cr_product,
    update_cr_product,
    toggle_cr_product,
    delete_cr_product,
    add_cr_stock,
    delete_cr_stock,
    get_cr_product_stock,
    verify_cr_slip,
    redeem_truemoney_voucher_cr,
    get_cr_monthly_revenue,
    get_cr_daily_revenue,
)

ALL_PACKAGE_MAP = {
    "upgrade_all":   {"label": "Upgrade Max All",  "price": 400, "runner": "run_upgrade_all_characters"},
    "unlock_all":    {"label": "Unlock All",        "price": 400, "runner": "run_unlock_all"},
    "trueform_all":  {"label": "True Form All",     "price": 200, "runner": "run_true_form_all"},
    "ultraform_all": {"label": "Ultra Form All",    "price": 200, "runner": "run_ultra_form_all"},
    "talents_all":   {"label": "Max Talents All",   "price": 300, "runner": "run_talents_max_all"},
    "crazed_all":    {"label": "Crazed All Cat",    "price": 70,  "runner": None},
    "manic_all":     {"label": "Manic All Cat",     "price": 125, "runner": None},
    "baki_all":      {"label": "Baki Pack",         "price": 150, "runner": None},
    "baki_upgrade_all": {"label": "Baki Pack + Upgrade", "price": 200, "runner": None},
}

CRAZED_CAT_IDS = list(range(91, 100))  # 91-99
BAKI_CAT_IDS = [789, 790, 791, 792, 793, 794]

def _fetch_event_packs_sync() -> list[dict]:
    """ดึง event_packs จาก Supabase
    Pack แสดงเมื่อ:
      - (enabled=true  AND ไม่มี starts_at หรือ starts_at ผ่านแล้ว)
      - OR starts_at ตั้งไว้และผ่านแล้ว (auto-schedule แม้ enabled=false)
    AND expires_at ยังไม่ถึง (หรือไม่ได้ตั้ง)
    """
    import httpx, datetime
    url = f"{SUPABASE_URL}/rest/v1/event_packs?select=*&order=sort_order.asc"
    headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
    try:
        r = httpx.get(url, headers=headers, timeout=5)
        packs = r.json() if r.status_code == 200 else []
        now = datetime.datetime.now(datetime.timezone.utc)
        def _iso(s):
            return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        result = []
        for p in packs:
            starts  = _iso(p["starts_at"])  if p.get("starts_at")  else None
            expires = _iso(p["expires_at"]) if p.get("expires_at") else None
            # หมดอายุแล้ว → ข้าม
            if expires and expires <= now:
                continue
            # starts_at ตั้งไว้และถึงเวลาแล้ว → แสดงเสมอ (auto-schedule)
            if starts and starts <= now:
                result.append(p)
                continue
            # starts_at ยังไม่ถึง → ไม่แสดง
            if starts and starts > now:
                continue
            # ไม่มี starts_at → ดูจาก enabled
            if p.get("enabled"):
                result.append(p)
        return result
    except Exception:
        return []

# Import เพิ่มเติมสำหรับ /api/orders/list
from payment import ORDER_DB

# โ”€โ”€ Cat image proxy โ€” disk cache โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€โ”€
CAT_CACHE_DIR = Path("pictures/cats")
CAT_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# semaphore ป้องกัน fetch พร้อมกันมากเกิน
_fetch_sem = asyncio.Semaphore(8)

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}

# URL patterns โ€” Miraheze เท่านั้น (Fandom block hotlink 403)
# pattern 1: Gatyachara_{id:03d}_f.png  โ’ cats ทั่วไป 836+ ตัว
# pattern 2: Uni{id}_s00.png            โ’ Ancient Egg series และ special cats
def _wikitide_url(fname: str) -> str:
    h = hashlib.md5(fname.encode()).hexdigest()
    return f"https://static.wikitide.net/battlecatswiki/{h[0]}/{h[:2]}/{fname}"

def _cat_img_urls(cat_id: int) -> list[str]:
    p3 = f"{cat_id:03d}"
    return [
        _wikitide_url(f"{cat_id}_1.png"),
        _wikitide_url(f"Gatyachara_{p3}_f.png"),
        f"https://battlecats.miraheze.org/wiki/Special:FilePath/Gatyachara_{p3}_f.png",
        f"https://battlecats.miraheze.org/wiki/Special:FilePath/Uni{cat_id}_s00.png",
    ]


async def _fetch_cat_image(cat_id: int) -> bytes | None:
    cache_path = CAT_CACHE_DIR / f"{cat_id}.png"
    if cache_path.exists():
        return cache_path.read_bytes()

    async with _fetch_sem:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            for url in _cat_img_urls(cat_id):
                try:
                    r = await client.get(url, headers=HEADERS)
                    ct = r.headers.get("content-type", "")
                    if r.status_code == 200 and ct.startswith("image"):
                        cache_path.write_bytes(r.content)
                        return r.content
                except Exception:
                    continue
    return None


# โฟลเดอร์เก็บ backup save files
BACKUP_DIR = Path("saves_backup")
BACKUP_DIR.mkdir(exist_ok=True)

# path ที่ bcsfe บันทึก SAVE_DATA ไว้
BCSFE_SAVE_PATH = Path.home() / "Documents" / "bcsfe" / "saves" / "SAVE_DATA"

def backup_save(transfer_code: str) -> str | None:
    """
    copy SAVE_DATA จาก bcsfe ไปเก็บใน saves_backup/
    ตั้งชื่อไฟล์ตาม timestamp + transfer code
    คืน path ที่บันทึก หรือ None ถ้าไม่พบไฟล์
    """
    try:
        if not BCSFE_SAVE_PATH.exists():
            print(f"[BACKUP] โ ๏ธ ไม่พบ SAVE_DATA ที่ {BCSFE_SAVE_PATH}")
            return None

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"SAVE_{timestamp}_{transfer_code[:8]}"
        dest = BACKUP_DIR / filename

        shutil.copy2(BCSFE_SAVE_PATH, dest)
        print(f"[BACKUP] โ… บันทึก save โ’ {dest}")
        return str(dest)
    except Exception as e:
        print(f"[BACKUP] โ backup ล้มเหลว: {e}")
        return None

# สร้าง FastAPI app
app = FastAPI(title="BCSFE Order System")

# BCSFE operations ต้องรันทีละ 1 เท่านั้น (SAVE_DATA ใช้ร่วมกัน)
import asyncio


_bcsfe_lock = asyncio.Lock()


async def run_bcsfe(fn, *args, **kwargs):
    """รัน BCSFE operation ภายใต้ lock โ€” ป้องกัน concurrent SAVE_DATA conflict"""
    async with _bcsfe_lock:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: fn(*args, **kwargs))


# ── Admin-only: endpoint ที่สั่ง BCSFE ตรงๆ ได้โดยไม่ต้องจ่ายเงิน (test_no_payment / orders_manager) ──
# เดิมไม่มีการเช็คสิทธิ์ ใครรู้ลิงก์ก็ยิงเพิ่มของ/dupe/checkID ได้ฟรี (หน้า test_no_payment ก็อยู่บน VPS)
# หน้าเว็บส่ง header X-Admin-User + X-Admin-Token (= password_hash แบบหน้า unban)
_admin_ok_cache: dict = {}   # (user, token) -> เวลาที่เช็คผ่านล่าสุด (กันยิง Supabase ทุกคำสั่ง)

async def require_admin(x_admin_user: str = Header(default=""), x_admin_token: str = Header(default="")):
    key = (x_admin_user, x_admin_token)
    now = time.time()
    if now - _admin_ok_cache.get(key, 0) < 300:
        return
    ok = await asyncio.get_running_loop().run_in_executor(None, verify_admin_session, x_admin_user, x_admin_token)
    if not ok:
        raise HTTPException(status_code=403, detail="ต้องเข้าสู่ระบบแอดมินก่อน (ไม่มีสิทธิ์)")
    _admin_ok_cache[key] = now

ADMIN_ONLY = [Depends(require_admin)]

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Cache-control middleware — browser cache static assets 1 day
from starlette.middleware.base import BaseHTTPMiddleware
class StaticCacheMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        p = request.url.path
        if p.startswith("/assets/") or p.startswith("/pictures/"):
            response.headers["Cache-Control"] = "public, max-age=86400"
        return response
app.add_middleware(StaticCacheMiddleware)

RECAPTCHA_SECRET = "6LegGB8tAAAAAMv-xcbRjLIpImI_K9Kreu8c6icI"

# ============= API Routes =============

@app.get("/api/debug-paths")
def debug_paths():
    p = _BASE_DIR / "pictures" / "codeshop"
    files = sorted([f.name for f in p.iterdir()])[:5] if p.exists() else []
    return {
        "base_dir": str(_BASE_DIR),
        "pictures_exists": (_BASE_DIR / "pictures").exists(),
        "code_shop_exists": p.exists(),
        "sample_files": files,
    }

@app.post("/api/verify-recaptcha")
async def verify_recaptcha(body: dict):
    token = (body or {}).get("token", "")
    if not token:
        return {"success": False}
    async with httpx.AsyncClient() as client:
        r = await client.post(
            "https://www.google.com/recaptcha/api/siteverify",
            data={"secret": RECAPTCHA_SECRET, "response": token},
        )
    result = r.json()
    ok = bool(result.get("success")) and float(result.get("score", 0)) >= 0.3
    return {"success": ok}

@app.get("/api/events")
def get_events():
    """ส่ง event_packs ที่ enabled และยังไม่หมดอายุ"""
    return _fetch_event_packs_sync()


@app.get("/api/promo")
def get_promo():
    """สถานะโปรลดราคา — assets/promo.js ใช้ยืนยันกับเวลาเซิร์ฟเวอร์ (และ PROMO_FORCE ตอนเทส local)"""
    return promo_info()


@app.get("/api/items")
def get_items():
    """
    ส่งข้อมูล ITEM_MAP, AMOUNT_OPTIONS, COUNTRIES และราคาสินค้า
    """
    return {
        "items": ITEM_MAP,
        "amounts": AMOUNT_OPTIONS,
        "countries": COUNTRIES,
        "prices": ITEM_PRICE,
    }

@app.post("/api/payment/create")
async def payment_create(order: OrderRequest):
    """สร้าง order โ€” รองรับ items, cat_ids, หรือทั้งสองพร้อมกัน"""
    has_items  = bool(order.items)
    has_unlock = bool(order.cat_ids)

    if not has_items and not has_unlock:
        raise HTTPException(status_code=400, detail="ต้องเลือก item หรือแมวที่จะปลดล็อคอย่างน้อย 1 รายการ")

    if order.country not in COUNTRIES:
        raise HTTPException(status_code=400, detail=f"Country ไม่ถูกต้อง: {order.country}")

    for item in order.items:
        if item.key in ALL_PACKAGE_MAP:
            continue  # all-package items bypass ITEM_MAP validation
        if item.key.startswith("ev_"):
            continue  # dynamic event pack keys — validated at execution time
        if item.key not in ITEM_MAP:
            raise HTTPException(status_code=400, detail=f"ไม่รู้จัก item: {item.key}")
        if item.amount <= 0:
            raise HTTPException(status_code=400, detail=f"จำนวน {item.key} ต้องมากกว่า 0")
        if item.amount > ITEM_MAP[item.key]["max"]:
            raise HTTPException(status_code=400, detail=f"{ITEM_MAP[item.key]['label']} เกินจำนวนสูงสุด ({ITEM_MAP[item.key]['max']})")

    # คำนวณราคา all-package items แยก แล้วรวมเข้า total
    _ev_packs_map = {p["id"]: p for p in _fetch_event_packs_sync()} if any(i.key.startswith("ev_") for i in order.items) else {}
    def _ev_price(key: str) -> int:
        if key.endswith("_unlock"):
            pid = key[3:-7]  # ev_baki_unlock → baki
            return (_ev_packs_map.get(pid) or {}).get("price_unlock") or 0
        elif key.endswith("_max"):
            pid = key[3:-4]  # ev_baki_max → baki
            return (_ev_packs_map.get(pid) or {}).get("price_max") or 0
        return 0

    pkg_extra = sum(
        promo_price(ALL_PACKAGE_MAP[item.key]["price"] if item.key in ALL_PACKAGE_MAP else _ev_price(item.key))
        for item in order.items
        if item.key in ALL_PACKAGE_MAP or item.key.startswith("ev_")
    )
    # pkg_extra = sum(
    #     ALL_PACKAGE_MAP[item.key]["price"] if item.key in ALL_PACKAGE_MAP else _ev_price(item.key)
    #     for item in order.items
    #     if item.key in ALL_PACKAGE_MAP or item.key.startswith("ev_")
    # )

    items_payload = []
    for item in order.items:
        d = {"key": item.key, "amount": item.amount}
        if item.cat_id is not None:
            d["cat_id"] = item.cat_id
        items_payload.append(d)

    payment_order = create_payment_order(
        transfer_code=order.transfer_code,
        confirmation_code=order.confirmation_code,
        country=order.country,
        items=items_payload,
        cat_ids=order.cat_ids,
        cat_unlock_total=_calc_cat_unlock_total(order.cat_ids) + pkg_extra,
        payment_method=order.payment_method,
        username=order.username or "",
    )

    resp = {
        "order_id":       payment_order["order_id"],
        "amount":         payment_order["amount"],
        "base_amount":    payment_order.get("base_amount", payment_order["amount"]),
        "truemoney_fee":  payment_order.get("truemoney_fee", 0),
        "qr_base64":      payment_order.get("qr_base64"),
        "expires_at":     payment_order["expires_at"],
        "payment_method": order.payment_method,
    }
    if order.payment_method == "truemoney":
        resp["truemoney_id"] = TRUEMONEY_ID
    return resp

@app.post("/api/payment/create-all-package/{package_type}")
async def payment_create_all_package(package_type: str, body: AllCatsRequest):
    """สร้าง order สำหรับแพ็กเกจ All (unlock_all, trueform_all, ฯลฯ) พร้อม QR"""
    if package_type not in ALL_PACKAGE_MAP:
        raise HTTPException(status_code=400, detail=f"ไม่รู้จัก package_type: {package_type}")
    price = ALL_PACKAGE_MAP[package_type]["price"]
    if price is None:
        raise HTTPException(status_code=400, detail="แพ็กเกจนี้ยังไม่เปิดขาย — กรุณาสอบถามเพิ่มเติม")
    if not body.transfer_code.strip() or not body.confirmation_code.strip():
        raise HTTPException(status_code=400, detail="กรุณากรอก Transfer Code และ Confirmation Code")
    if body.country not in COUNTRIES:
        raise HTTPException(status_code=400, detail=f"Country ไม่ถูกต้อง: {body.country}")
    order = create_all_package_order(
        transfer_code=body.transfer_code.strip(),
        confirmation_code=body.confirmation_code.strip(),
        country=body.country,
        package_type=package_type,
        amount=promo_price(price),
        # amount=price,
        payment_method=body.payment_method,
    )
    resp = {"order_id": order["order_id"], "amount": order["amount"],
            "base_amount": order.get("base_amount", order["amount"]),
            "truemoney_fee": order.get("truemoney_fee", 0),
            "qr_base64": order.get("qr_base64"), "expires_at": order["expires_at"],
            "payment_method": body.payment_method}
    if body.payment_method == "truemoney":
        resp["truemoney_id"] = TRUEMONEY_ID
    return resp


@app.post("/api/payment/create-unlock")
async def payment_create_unlock(body: UnlockPaymentRequest):
    """สร้าง order ปลดล็อคแมว พร้อม QR PromptPay"""
    if not body.cat_ids:
        raise HTTPException(status_code=400, detail="ต้องเลือกแมวอย่างน้อย 1 ตัว")
    if body.total <= 0:
        raise HTTPException(status_code=400, detail="ยอดชำระต้องมากกว่า 0")

    order = create_unlock_order(
        transfer_code=body.transfer_code,
        confirmation_code=body.confirmation_code,
        country=body.country,
        cat_ids=body.cat_ids,
        amount=body.total,
        payment_method=body.payment_method,
    )
    resp = {
        "order_id":       order["order_id"],
        "amount":         order["amount"],
        "base_amount":    order.get("base_amount", order["amount"]),
        "truemoney_fee":  order.get("truemoney_fee", 0),
        "qr_base64":      order.get("qr_base64"),
        "expires_at":     order["expires_at"],
        "payment_method": body.payment_method,
    }
    if body.payment_method == "truemoney":
        resp["truemoney_id"] = TRUEMONEY_ID
    return resp


PER_CAT_RUNNER = {
    "upgrade_cat":      "run_upgrade_characters",
    "upgrade_plus_cat": "run_upgrade_plus_characters",
    "trueform_cat":     "run_true_form_characters",
    "ultraform_cat":    "run_ultra_form_characters",
    "talents_cat":      "run_talents_max_characters",
}


def _run_bcsfe_steps(order: dict, tc: str, cc: str) -> dict:
    """Run BCSFE steps in strict order:
    items → unlock (cat/all) → upgrade (cat/all) → trueform (cat/all)
          → ultraform (cat/all) → talents (cat/all)
    """
    from collections import defaultdict

    all_pkg_keys    = set(ALL_PACKAGE_MAP.keys())
    per_cat_keys    = set(PER_CAT_RUNNER.keys())
    all_order_items = order.get("items") or []

    # ── Separate item categories ──
    regular_items = [i for i in all_order_items
                     if i["key"] not in all_pkg_keys
                     and i["key"] not in per_cat_keys
                     and not i["key"].startswith("ev_")]
    per_cat_items = [i for i in all_order_items if i["key"] in per_cat_keys]
    all_pkg_items = [i for i in all_order_items if i["key"] in all_pkg_keys]

    # Group per-cat by service key
    per_cat_groups: dict[str, list[int]] = defaultdict(list)
    for item in per_cat_items:
        if item.get("cat_id") is not None:
            per_cat_groups[item["key"]].append(item["cat_id"])

    # All-package keys in this order (include legacy package_type field)
    all_pkg_set: set[str] = {i["key"] for i in all_pkg_items}
    if order.get("package_type") and order["package_type"] in ALL_PACKAGE_MAP:
        all_pkg_set.add(order["package_type"])

    cur_tc, cur_cc = tc, cc
    summary: list[dict] = []

    def _fail(r: dict) -> dict:
        """Propagate failure, carrying the latest TC the runner obtained (if any)."""
        err = {"success": False, "error": r["error"]}
        latest = r.get("latest_transfer_code")
        if latest:
            err["latest_tc"] = latest.get("transfer")
            err["latest_cc"] = latest.get("confirmation")
        return err

    def _upd(codes):
        nonlocal cur_tc, cur_cc
        if isinstance(codes, dict):
            cur_tc = codes.get("transfer", cur_tc)
            cur_cc = codes.get("confirmation", cur_cc)
        elif codes:
            cur_tc = codes
            cur_cc = None

    def _runner():
        return BCSFERunner(transfer=cur_tc, confirm=cur_cc, country=order["country"])

    def _call(method, *args):
        return getattr(_runner(), method)(*args)

    # ไอเทมที่ต้องอัปโหลดผ่าน CLI (rare/lucky ticket) แยกไปทำขั้นสุดท้าย
    # เคสจริง 7 พ.ย. 69 (ออเดอร์ 8A20E93B): เซฟที่ CLI อัปโหลดของบางบัญชี bcsfe โหลดต่อไม่ได้
    # (FailedToLoadError: year 0 is out of range) -> ขั้นปลดล็อคแมวที่ตามมาพังทุกครั้ง
    # ให้ CLI อยู่ท้ายสุด จะได้ไม่มีขั้นไหนต้องโหลดเซฟหลัง CLI อีก
    CLI_ITEM_KEYS = ("rare_ticket", "lucky_ticket")
    cli_items     = [i for i in regular_items if i["key"] in CLI_ITEM_KEYS]
    regular_items = [i for i in regular_items if i["key"] not in CLI_ITEM_KEYS]

    # ── Step 1: Regular items (cat food, XP, tickets …) ──
    if regular_items:
        r = _call("run", regular_items)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary += [{"item": ITEM_MAP[i["key"]]["label"], "amount": i["amount"]}
                    for i in regular_items if i["key"] in ITEM_MAP]
        print(f"[BCSFE] items done -> tc={cur_tc}")

    # ── Step 2: Unlock ──
    cat_ids = order.get("cat_ids") or []
    if cat_ids or order.get("order_type") == "unlock":
        r = _call("run_unlock_characters", cat_ids)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": f"ปลดล็อค {len(cat_ids)} ตัว", "amount": len(cat_ids)})
        print(f"[BCSFE] unlock_cat done -> tc={cur_tc}")

    if "unlock_all" in all_pkg_set:
        r = _call("run_unlock_all")
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Unlock All", "amount": 1})
        print(f"[BCSFE] unlock_all done -> tc={cur_tc}")

    if "crazed_all" in all_pkg_set:
        r = _call("run_unlock_characters", CRAZED_CAT_IDS)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Crazed All Cat (Unlock #91-99)", "amount": 9})
        print(f"[BCSFE] crazed_all done -> tc={cur_tc}")

    if "baki_all" in all_pkg_set:
        r = _call("run_unlock_characters", BAKI_CAT_IDS)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Baki Pack (Unlock #789-794)", "amount": 6})
        print(f"[BCSFE] baki_all done -> tc={cur_tc}")

    if "baki_upgrade_all" in all_pkg_set:
        r = _call("run_unlock_characters", BAKI_CAT_IDS)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        r = _call("run_upgrade_characters", BAKI_CAT_IDS)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Baki Pack + Upgrade (Unlock+Max #789-794)", "amount": 6})
        print(f"[BCSFE] baki_upgrade_all done -> tc={cur_tc}")

    # ── Step 3: Upgrade Max ──
    if "upgrade_cat" in per_cat_groups:
        ids = per_cat_groups["upgrade_cat"]
        r = _call("run_upgrade_characters", ids)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": f"Upgrade Max ({len(ids)} ตัว)", "amount": len(ids)})
        print(f"[BCSFE] upgrade_cat x{len(ids)} done -> tc={cur_tc}")

    if "upgrade_plus_cat" in per_cat_groups:
        ids = per_cat_groups["upgrade_plus_cat"]
        r = _call("run_upgrade_plus_characters", ids)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": f"Upgrade Max + ({len(ids)} ตัว)", "amount": len(ids)})
        print(f"[BCSFE] upgrade_plus_cat x{len(ids)} done -> tc={cur_tc}")

    if "upgrade_all" in all_pkg_set:
        r = _call("run_upgrade_all_characters")
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Upgrade Max All", "amount": 1})
        print(f"[BCSFE] upgrade_all done -> tc={cur_tc}")

    # ── Step 4: True Form ──
    if "trueform_cat" in per_cat_groups:
        ids = per_cat_groups["trueform_cat"]
        r = _call("run_true_form_characters", ids)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": f"True Form ({len(ids)} ตัว)", "amount": len(ids)})
        print(f"[BCSFE] trueform_cat x{len(ids)} done -> tc={cur_tc}")

    if "trueform_all" in all_pkg_set:
        r = _call("run_true_form_all")
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "True Form All", "amount": 1})
        print(f"[BCSFE] trueform_all done -> tc={cur_tc}")

    if "manic_all" in all_pkg_set:
        r = _call("run_true_form_characters", CRAZED_CAT_IDS)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Manic All Cat (True Form #91-99)", "amount": 9})
        print(f"[BCSFE] manic_all done -> tc={cur_tc}")

    # ── Dynamic event packs (ev_* keys) ──
    _ev_keys = [i["key"] for i in all_order_items if i["key"].startswith("ev_")]
    if _ev_keys:
        _ev_packs_run = {p["id"]: p for p in _fetch_event_packs_sync()}
        for ev_key in _ev_keys:
            # parse pack_id และ variant จาก key เช่น ev_baki_unlock
            tail = ev_key[3:]  # baki_unlock
            if tail.endswith("_unlock"):
                pack_id, variant = tail[:-7], "unlock"
            elif tail.endswith("_max"):
                pack_id, variant = tail[:-4], "max"
            else:
                pack_id, variant = tail, "unlock"

            pack = _ev_packs_run.get(pack_id)
            if not pack:
                summary.append({"item": f"[SKIP] event pack ไม่พบหรือหมดอายุ: {pack_id}", "amount": 0})
                print(f"[BCSFE] {ev_key} — pack not found/expired")
                continue

            cat_ids = pack.get("cat_ids") or []
            actions = pack.get("actions_unlock") if variant == "unlock" else (pack.get("actions_max") or [])
            if not actions:
                summary.append({"item": f"[SKIP] {pack['label']} — ไม่มี actions สำหรับ {variant}", "amount": 0})
                continue

            for action in actions:
                if action == "unlock":
                    r = _call("run_unlock_characters", cat_ids)
                elif action == "upgrade":
                    r = _call("run_upgrade_characters", cat_ids)
                elif action == "trueform":
                    r = _call("run_true_form_characters", cat_ids)
                elif action == "ultraform":
                    r = _call("run_ultra_form_characters", cat_ids)
                else:
                    continue
                if not r["success"]: return _fail(r)
                _upd(r["new_transfer_code"])

            lbl = f"{pack['label']} ({'Max' if variant == 'max' else 'Unlock'})"
            summary.append({"item": lbl, "amount": len(cat_ids)})
            print(f"[BCSFE] {ev_key} done -> tc={cur_tc}")

    # ── Step 5: Ultra Form ──
    if "ultraform_cat" in per_cat_groups:
        ids = per_cat_groups["ultraform_cat"]
        r = _call("run_ultra_form_characters", ids)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": f"Ultra Form ({len(ids)} ตัว)", "amount": len(ids)})
        print(f"[BCSFE] ultraform_cat x{len(ids)} done -> tc={cur_tc}")

    if "ultraform_all" in all_pkg_set:
        r = _call("run_ultra_form_all")
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Ultra Form All", "amount": 1})
        print(f"[BCSFE] ultraform_all done -> tc={cur_tc}")

    # ── Step 6: Talent Max ──
    if "talents_cat" in per_cat_groups:
        ids = per_cat_groups["talents_cat"]
        r = _call("run_talents_max_characters", ids)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": f"Talent Max ({len(ids)} ตัว)", "amount": len(ids)})
        print(f"[BCSFE] talents_cat x{len(ids)} done -> tc={cur_tc}")

    if "talents_all" in all_pkg_set:
        r = _call("run_talents_max_all")
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary.append({"item": "Max Talents All", "amount": 1})
        print(f"[BCSFE] talents_all done -> tc={cur_tc}")

    # -- Step 7: Stage operations --
    stages_config = order.get("stages_config") or {}
    if stages_config:
        story_ch  = stages_config.get("story_chapters", [])
        treasure_ch = stages_config.get("treasure_chapters", [])
        zombie_ch = stages_config.get("zombie_chapters", [])
        legend_types = stages_config.get("legend_types", [])
        max_crown = stages_config.get("max_crown", 4)
        aku_unlock = stages_config.get("aku_unlock", False)
        aku_chapters = stages_config.get("aku_chapters", False)

        if story_ch:
            r = _call("run_clear_story_chapters", story_ch)
            if not r["success"]: return _fail(r)
            _upd(r["new_transfer_code"])
            ch_names = [f"Ch.{c}" for c in story_ch]
            summary.append({"item": "Clear Story: " + ", ".join(ch_names), "amount": len(story_ch)})
            print(f"[BCSFE] story_clear done -> tc={cur_tc}")

        if treasure_ch:
            r = _call("run_set_treasure_chapters", treasure_ch, 3)
            if not r["success"]: return _fail(r)
            _upd(r["new_transfer_code"])
            ch_names = [f"Ch.{c}" for c in treasure_ch]
            summary.append({"item": "Gold Treasure: " + ", ".join(ch_names), "amount": len(treasure_ch)})
            print(f"[BCSFE] treasure done -> tc={cur_tc}")

        if zombie_ch:
            r = _call("run_clear_outbreak_chapters", zombie_ch)
            if not r["success"]: return _fail(r)
            _upd(r["new_transfer_code"])
            ch_names = [f"Ch.{c}" for c in zombie_ch]
            summary.append({"item": "Zombie Clear: " + ", ".join(ch_names), "amount": len(zombie_ch)})
            print(f"[BCSFE] zombie done -> tc={cur_tc}")

        if legend_types:
            legend_crowns = stages_config.get("legend_crowns", {})
            if legend_crowns:
                for lt in legend_types:
                    crown = max(1, min(4, int(legend_crowns.get(lt, max_crown))))
                    r = _call("run_clear_legends", [lt], crown)
                    if not r["success"]: return _fail(r)
                    _upd(r["new_transfer_code"])
                    summary.append({"item": f"Legend {lt.upper()} {crown}crown", "amount": 1})
                    print(f"[BCSFE] legend {lt} {crown}crown done -> tc={cur_tc}")
            else:
                r = _call("run_clear_legends", legend_types, max_crown)
                if not r["success"]: return _fail(r)
                _upd(r["new_transfer_code"])
                summary.append({"item": f"Legend ({', '.join(legend_types).upper()}) {max_crown}crown", "amount": len(legend_types)})
                print(f"[BCSFE] legends done -> tc={cur_tc}")

        if aku_unlock or aku_chapters:
            r = _call("run_aku", aku_unlock, aku_chapters)
            if not r["success"]: return _fail(r)
            _upd(r["new_transfer_code"])
            if aku_unlock:   summary.append({"item": "Aku Realm Unlock", "amount": 1})
            if aku_chapters: summary.append({"item": "Aku Chapters Clear", "amount": 1})
            print(f"[BCSFE] aku done -> tc={cur_tc}")

        # Normal Event Stages
        event_stage_ids = stages_config.get("event_stage_ids", [])
        if event_stage_ids:
            r = _call("run_clear_event_stages", event_stage_ids)
            if not r["success"]: return _fail(r)
            _upd(r.get("new_transfer_code", cur_tc))
            summary.append({"item": f"Normal Event Stages ({len(event_stage_ids)} ด่าน)", "amount": len(event_stage_ids)})
            print(f"[BCSFE] event_stages done ({len(event_stage_ids)} maps) -> tc={cur_tc}")

    # ── Step สุดท้าย: ไอเทม CLI (rare/lucky ticket) ──
    if cli_items:
        r = _call("run", cli_items)
        if not r["success"]: return _fail(r)
        _upd(r["new_transfer_code"])
        summary += [{"item": ITEM_MAP[i["key"]]["label"], "amount": i["amount"]}
                    for i in cli_items if i["key"] in ITEM_MAP]
        print(f"[BCSFE] cli items done -> tc={cur_tc}")

    return {"success": True, "new_tc": cur_tc, "new_cc": cur_cc, "summary": summary}


@app.post("/api/payment/create-stages")
async def payment_create_stages(body: StagesPaymentRequest):
    """สร้าง order สำหรับปลดล็อคด่าน"""
    if not body.transfer_code.strip() or not body.confirmation_code.strip():
        raise HTTPException(status_code=400, detail="กรุณากรอก Transfer Code และ Confirmation Code")
    if body.country not in COUNTRIES:
        raise HTTPException(status_code=400, detail=f"Country ไม่ถูกต้อง: {body.country}")
    cfg = body.stages_config
    if not any([cfg.story_chapters, cfg.treasure_chapters, cfg.zombie_chapters,
                cfg.legend_types, cfg.aku_unlock, cfg.aku_chapters,
                cfg.event_stage_ids]):
        raise HTTPException(status_code=400, detail="กรุณาเลือกบริการอย่างน้อย 1 อย่าง")
    correct_amount = _calc_stages_price(cfg)
    if correct_amount <= 0:
        raise HTTPException(status_code=400, detail="ไม่พบราคาสำหรับบริการที่เลือก")

    order = create_stages_order(
        transfer_code=body.transfer_code.strip(),
        confirmation_code=body.confirmation_code.strip(),
        country=body.country,
        stages_config=cfg.dict(),
        amount=correct_amount,
        payment_method=body.payment_method,
        username=body.username or "",
    )
    resp = {
        "order_id":      order["order_id"],
        "amount":        order["amount"],
        "base_amount":   order.get("base_amount", order["amount"]),
        "truemoney_fee": order.get("truemoney_fee", 0),
        "qr_base64":     order.get("qr_base64"),
        "expires_at":    order["expires_at"],
        "payment_method": body.payment_method,
    }
    if body.payment_method == "truemoney":
        resp["truemoney_id"] = TRUEMONEY_ID
    return resp


def _done_order_response(order: dict):
    """ออเดอร์ที่ทำเสร็จแล้ว → คืนรหัสใหม่ในรูปแบบเดียวกับตอนสำเร็จครั้งแรก (idempotent)"""
    if order.get("status") != "done" or not order.get("new_transfer_code"):
        return None
    print(f"[ORDER] {order.get('order_id')} ส่งซ้ำหลังเสร็จแล้ว → คืนรหัสเดิม")
    return {
        "success":               True,
        "already_done":          True,
        "new_transfer_code":     order["new_transfer_code"],
        "new_confirmation_code": order.get("new_confirmation_code"),
        "summary":               [],
        "wallet_credited":       None,
    }


@app.post("/api/payment/verify/{order_id}")
async def payment_verify(order_id: str, slip: UploadFile = File(...)):
    """เช็คสลิป และ ถ้าผ่าน ให้รัน BCSFE ต่อ"""
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")

    # ทำเสร็จแล้ว (เช่น เน็ตหลุดตอนได้ผลครั้งแรก แล้วลูกค้ากดส่งซ้ำ) → ส่งรหัสเดิมกลับ ไม่ตรวจสลิปซ้ำ
    done_resp = _done_order_response(order)
    if done_resp:
        return done_resp

    if is_order_expired(order):
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาสั่งใหม่")

    # bcsfe_failed = ชำระแล้วแต่ code ผิด โ’ บอก frontend ให้แสดง retry form
    if order["status"] == "bcsfe_failed":
        return {"success": False, "bcsfe_failed": True,
                "error": "สลิปผ่านแล้วแต่ Code ไม่ถูกต้อง กรุณากรอก Code ใหม่"}

    if order["status"] in ("paid", "done", "retrying"):
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")

    slip_bytes = await slip.read()
    slip_result = await verify_slip(slip_bytes, order_id)
    if not slip_result["success"]:
        raise HTTPException(status_code=400, detail=slip_result["reason"])

    transaction_id = slip_result.get("transaction_id", "")

    try:
        step_result = await run_bcsfe(_run_bcsfe_steps, order, order["transfer_code"], order["confirmation_code"])

        if not step_result["success"]:
            latest_tc = step_result.get("latest_tc")
            latest_cc = step_result.get("latest_cc")
            update_order_status(order_id, "bcsfe_failed", {
                "error": step_result["error"],
                "latest_transfer_code":     latest_tc,
                "latest_confirmation_code": latest_cc,
            })
            return {
                "success": False, "bcsfe_failed": True,
                "error": step_result["error"],
                "latest_transfer_code":     latest_tc,
                "latest_confirmation_code": latest_cc,
            }

        new_tc, new_cc = step_result["new_tc"], step_result["new_cc"]
        mark_slip_used(transaction_id)
        backup_save(new_tc or order["transfer_code"])
        update_order_status(order_id, "done", {
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "done_at":               datetime.now(_tz.utc).isoformat(),
        })
        surplus = slip_result.get("surplus", 0)
        if surplus > 0 and order.get("username"):
            credit_wallet(order["username"], surplus)
        return {
            "success":               True,
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "summary":               step_result["summary"],
            "wallet_credited":       surplus if surplus > 0 else None,
        }

    except HTTPException:
        raise
    except Exception as e:
        # ให้ลูกค้ากรอกรหัสใหม่ได้ทันที เหมือนกรอกรหัสผิดปกติ (เดิมค้างเป็น "paid" ตลอด เช่น วางลิงก์ลงช่อง Transfer Code)
        update_order_status(order_id, "bcsfe_failed", {"error": f"เกิดข้อผิดพลาด: {e}"})
        return {
            "success": False, "bcsfe_failed": True,
            "error": "Transfer Code หรือ Confirmation Code ไม่ถูกต้อง กรุณากรอกรหัสจากเกมใหม่อีกครั้ง",
            "latest_transfer_code": None, "latest_confirmation_code": None,
        }
        # raise HTTPException(status_code=500, detail=f"เกิดข้อผิดพลาด: {e}")

@app.post("/api/payment/retry-tc/{order_id}")
async def retry_tc(order_id: str):
    """ลูกค้ากด retry เอง — re-run CLI items จาก backup save"""
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order")
    if order.get("status") != "done":
        raise HTTPException(status_code=400, detail="order ยังไม่สำเร็จ")

    retry_count = order.get("retry_count", 0)
    if retry_count >= 3:
        raise HTTPException(status_code=400, detail="ใช้สิทธิ์ retry ครบ 3 ครั้งแล้ว กรุณาติดต่อแอดมิน")

    items = order.get("items") or []
    cli_items = [i for i in items if i.get("key") in ("rare_ticket", "lucky_ticket")]
    if not cli_items:
        raise HTTPException(status_code=400, detail="order นี้ไม่มี CLI items (rare/lucky ticket)")

    # หา backup file (pre-CLI state) สำหรับ baseline
    original_tc = order.get("transfer_code", "")
    backup_path = None
    if original_tc:
        backup_dir = Path("saves_backup")
        matches = sorted(backup_dir.glob(f"*_{original_tc[:8]}"),
                         key=lambda f: f.stat().st_mtime, reverse=True)
        if matches:
            backup_path = matches[0]

    latest_tc = order.get("new_transfer_code") or order.get("transfer_code", "")
    latest_cc = order.get("new_confirmation_code") or order.get("confirmation_code", "")
    runner = BCSFERunner(
        transfer=latest_tc,
        confirm=latest_cc,
        country=order.get("country", "en"),
    )
    result = runner.run_retry_fresh(cli_items, backup_path=backup_path)
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "retry ล้มเหลว"))

    new_tc = result["transfer"]
    new_cc = result["confirmation"]
    update_order_status(order_id, "done", {
        "new_transfer_code":     new_tc,
        "new_confirmation_code": new_cc,
        "retry_count":           retry_count + 1,
        "last_retry_at":         datetime.now(_tz.utc).isoformat(),
    })
    return {"success": True, "new_transfer_code": new_tc, "new_confirmation_code": new_cc}


@app.post("/api/payment/verify-voucher/{order_id}")
async def payment_verify_voucher(order_id: str, body: VoucherRedeemRequest):
    """verify TrueMoney ด้วยโค้ดซองอั่งเป่า แล้วรัน BCSFE ต่อ"""
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")

    done_resp = _done_order_response(order)
    if done_resp:
        return done_resp

    if is_order_expired(order):
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาสั่งใหม่")

    if order["status"] == "bcsfe_failed":
        return {"success": False, "bcsfe_failed": True,
                "error": "สลิปแล้วแต่ Code ไม่ถูกต้อง กรุณากรอก Code ใหม่"}

    if order["status"] in ("paid", "done", "retrying"):
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")

    voucher_result = await redeem_truemoney_voucher(body.voucher_code, order_id)
    if voucher_result.get("insufficient"):
        return {
            "success":      False,
            "insufficient": True,
            "credited":     voucher_result.get("credited", 0),
            "remaining":    voucher_result.get("remaining", 0),
            "reason":       voucher_result.get("reason", ""),
        }
    if not voucher_result["success"]:
        raise HTTPException(status_code=400, detail=voucher_result["reason"])

    transaction_id = voucher_result.get("transaction_id", "")

    # Credit surplus ทันทีหลัง redeem ซองสำเร็จ — ไม่รอ BCSFE
    surplus = voucher_result.get("surplus", 0)
    if surplus > 0 and order.get("username"):
        credit_wallet(order["username"], surplus)
        print(f"[ANGPAO] surplus ฿{surplus} → wallet ของ {order.get('username')}")

    try:
        step_result = await run_bcsfe(_run_bcsfe_steps, order, order["transfer_code"], order["confirmation_code"])

        if not step_result["success"]:
            latest_tc = step_result.get("latest_tc")
            latest_cc = step_result.get("latest_cc")
            update_order_status(order_id, "bcsfe_failed", {
                "error": step_result["error"],
                "latest_transfer_code":     latest_tc,
                "latest_confirmation_code": latest_cc,
            })
            return {
                "success": False, "bcsfe_failed": True,
                "error": step_result["error"],
                "latest_transfer_code":     latest_tc,
                "latest_confirmation_code": latest_cc,
                "wallet_credited":          surplus if surplus > 0 else None,
            }

        new_tc, new_cc = step_result["new_tc"], step_result["new_cc"]
        mark_slip_used(transaction_id)
        backup_save(new_tc or order["transfer_code"])
        update_order_status(order_id, "done", {
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "done_at":               datetime.now(_tz.utc).isoformat(),
        })
        return {
            "success":               True,
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "summary":               step_result["summary"],
            "wallet_credited":       surplus if surplus > 0 else None,
        }

    except HTTPException:
        raise
    except Exception as e:
        # ให้ลูกค้ากรอกรหัสใหม่ได้ทันที เหมือนกรอกรหัสผิดปกติ (เดิมค้างเป็น "paid" ตลอด เช่น วางลิงก์ลงช่อง Transfer Code)
        update_order_status(order_id, "bcsfe_failed", {"error": f"เกิดข้อผิดพลาด: {e}"})
        return {
            "success": False, "bcsfe_failed": True,
            "error": "Transfer Code หรือ Confirmation Code ไม่ถูกต้อง กรุณากรอกรหัสจากเกมใหม่อีกครั้ง",
            "latest_transfer_code": None, "latest_confirmation_code": None,
        }
        # raise HTTPException(status_code=500, detail=f"เกิดข้อผิดพลาด: {e}")


# ══════════════════════════════════════════
# LOYALTY ENDPOINTS
# ══════════════════════════════════════════

def _loyalty_items_for_tier(tier: int, cycles: int) -> list:
    """สร้างรายการ items ตาม loyalty tier และจำนวน cycles
    หมายเหตุ: catfruit/catseye ส่ง 1 item — runner เพิ่มทุก sub_type อัตโนมัติ"""
    if tier == 200:
        return [
            {"key": "normal_ticket", "amount": 100 * cycles},
            {"key": "leadership",    "amount": 30  * cycles},
            {"key": "catfruit",      "amount": 30  * cycles},  # runner เพิ่มทุก 29 ประเภทเอง
        ]

    elif tier == 500:
        return [
            {"key": "catfruit",       "amount": 100 * cycles},  # runner เพิ่มทุก 29 ประเภทเอง
            {"key": "platinum_shard", "amount": 30  * cycles},
            {"key": "xp",             "amount": 99999999},       # max เสมอ ไม่คูณ cycles
        ]

    elif tier == 1000:
        return [
            {"key": "legend_ticket",  "amount": 2  * cycles},
            {"key": "platinum_shard", "amount": 30 * cycles},
            {"key": "catseye",        "amount": 100 * cycles},  # runner เพิ่มทุก 6 ประเภทเอง
        ]

    return []


@app.get("/api/loyalty/status")
def loyalty_status_endpoint(username: str):
    loyalty     = get_user_loyalty(username)
    total_spent = loyalty["total_spent"]
    r200  = loyalty["redeemed_tier200"]
    r500  = loyalty["redeemed_tier500"]
    r1000 = loyalty["redeemed_tier1000"]

    # sequential cycle: ฿200 → ฿500 → ฿1000 → วน
    completed = total_spent // 1000   # จบกี่ cycle แล้ว
    remainder = total_spent % 1000    # ยอดในรอบปัจจุบัน (0-999)

    max_200  = completed + (1 if remainder >= 200  else 0)
    max_500  = completed + (1 if remainder >= 500  else 0)
    max_1000 = completed

    avail_200  = max(0, max_200  - r200)
    avail_500  = max(0, max_500  - r500)
    avail_1000 = max(0, max_1000 - r1000)

    tiers_data = {
        "tier200": {
            "redeemed":      r200,
            "earned":        max_200,
            "available":     avail_200,
            "progress_baht": min(remainder, 200),
            "progress_pct":  min(100.0, round(remainder / 200 * 100, 1)),
        },
        "tier500": {
            "redeemed":      r500,
            "earned":        max_500,
            "available":     avail_500,
            "progress_baht": min(remainder, 500),
            "progress_pct":  min(100.0, round(remainder / 500 * 100, 1)),
        },
        "tier1000": {
            "redeemed":      r1000,
            "earned":        max_1000,
            "available":     avail_1000,
            "progress_baht": remainder,
            "progress_pct":  round(remainder / 1000 * 100, 1),
        },
    }

    return {
        "username":                username,
        "total_spent":             total_spent,
        # backward compat
        "loyalty_redeemed_cycles": r200,
        "available_cycles":        avail_200,
        "progress_baht":           remainder,
        "progress_pct":            round(remainder / 1000 * 100, 1),
        "next_reward_at":          (completed + 1) * 1000,
        # multi-tier
        "tiers":        tiers_data,
        "cycle_spent":  remainder,
        "cycle_number": completed,
        "cycle_total":  1000,
    }


@app.post("/api/loyalty/redeem")
async def loyalty_redeem(body: LoyaltyRedeemRequest):
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="session ไม่ถูกต้อง — กรุณาเข้าสู่ระบบใหม่")

    tier = body.tier
    if tier not in (200, 500, 1000):
        raise HTTPException(status_code=400, detail="tier ไม่ถูกต้อง (200/500/1000)")

    loyalty     = get_user_loyalty(body.username)
    total_spent = loyalty["total_spent"]
    redeemed    = loyalty[f"redeemed_tier{tier}"]

    # sequential cycle formula (เหมือน status endpoint)
    completed = total_spent // 1000
    remainder = total_spent % 1000
    if tier == 200:
        max_tier = completed + (1 if remainder >= 200 else 0)
    elif tier == 500:
        max_tier = completed + (1 if remainder >= 500 else 0)
    else:  # 1000
        max_tier = completed

    available = max(0, max_tier - redeemed)
    if available <= 0:
        raise HTTPException(status_code=400, detail=f"ยังไม่มีรอบที่พร้อม redeem (ซื้อครบ ฿{tier} ถึงจะแลกได้)")

    cycles = max(1, min(body.cycles, available))
    items  = _loyalty_items_for_tier(tier, cycles)
    runner = BCSFERunner(body.transfer_code, body.confirmation_code, body.country)
    result = runner.run(items)

    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "BCSFE error"))

    codes  = result["new_transfer_code"]
    new_tc = codes.get("transfer")      if isinstance(codes, dict) else codes
    new_cc = codes.get("confirmation")  if isinstance(codes, dict) else None
    add_loyalty_redeemed_tier(body.username, tier, cycles)
    save_loyalty_redemption(body.username, cycles, new_tc or "", new_cc or "",
                            body.transfer_code, body.country, tier)
    return {
        "success":               True,
        "new_transfer_code":     new_tc,
        "new_confirmation_code": new_cc,
        "cycles_redeemed":       cycles,
        "cycles_remaining":      available - cycles,
        "tier":                  tier,
    }


@app.get("/api/loyalty/history/{username}")
async def loyalty_history(username: str):
    rows = get_loyalty_redemptions(username)
    return {"history": rows}


@app.post("/api/loyalty/retry-tc/{redemption_id}")
async def loyalty_retry_tc(redemption_id: str):
    """ขอ TC ใหม่ — โหลด backup (post-items) → ปล่อย TC ใหม่ โดยไม่ re-add items
    (backup ถ่ายหลังเพิ่มของแล้ว ดังนั้นแค่ get_codes ใหม่ ไม่ต้องเพิ่มซ้ำ)"""
    import glob as _glob
    rec = get_loyalty_redemption_by_id(redemption_id)
    if not rec:
        raise HTTPException(status_code=404, detail="ไม่พบ redemption record")

    original_tc = rec.get("original_transfer_code", "")
    country     = rec.get("country") or "en"

    # หา backup ที่มี items อยู่แล้ว (ถ่ายหลัง run)
    backup_bytes = None
    if original_tc:
        tc_prefix = original_tc[:8]
        matches = _glob.glob(str(Path("saves_backup") / f"*_{tc_prefix}"))
        if matches:
            latest = max(matches, key=lambda f: Path(f).stat().st_mtime)
            with open(latest, "rb") as f:
                backup_bytes = f.read()

    if not backup_bytes:
        raise HTTPException(status_code=404, detail="ไม่พบ backup file — เกิน 30 วันหรือยังไม่มี")

    cc_map = {"1": "en", "2": "jp", "3": "kr", "4": "tw", "en": "en", "jp": "jp", "kr": "kr", "tw": "tw"}
    cc_str = cc_map.get(str(country), "en")
    runner = BCSFERunner(transfer="dummy", confirm="dummy", country=cc_str)
    result = await run_bcsfe(lambda: runner.run_unban_from_backup(backup_bytes))
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "retry ล้มเหลว"))

    new_tc = result["new_transfer_code"]
    new_cc = result["new_confirmation_code"]
    update_loyalty_redemption_tc(redemption_id, new_tc or "", new_cc or "")
    return {"success": True, "new_transfer_code": new_tc, "new_confirmation_code": new_cc}


def _event_pack_names_map() -> dict:
    """ชื่อ/ราคา event pack ทุกตัว รวมที่ปิดหรือหมดอายุแล้ว — ใช้แสดงผลประวัติออเดอร์เท่านั้น
    (_fetch_event_packs_sync กรองแพ็คที่หมดอายุออก ออเดอร์เก่าจะหาชื่อไม่เจอ)"""
    try:
        with httpx.Client(timeout=6) as client:
            r = client.get(
                f"{SUPABASE_URL}/rest/v1/event_packs",
                params={"select": "id,label,label_max,price_unlock,price_max"},
                headers={"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"},
            )
        return {p["id"]: p for p in r.json()} if r.status_code == 200 else {}
    except Exception:
        return {}


def _items_display(order: dict, ev_map: dict | None = None) -> list[dict]:
    """แปลง items ของ order (key/amount) เป็น [{name, price}] สำหรับแสดงผลหน้าเว็บ
    ev_map: ส่งมาเมื่อแปลงหลายออเดอร์พร้อมกัน จะได้ไม่ดึง event_packs ซ้ำทุกออเดอร์"""
    from payment import ITEM_PRICE
    items = order.get("items") or []
    if ev_map is None:
        ev_map = _event_pack_names_map() if any(str(i.get("key", "")).startswith("ev_") for i in items) else {}
    out = []
    for it in items:
        key = str(it.get("key", ""))
        amount = it.get("amount")
        name, price = key, 0
        if key.startswith("ev_"):
            tail = key[3:]
            if tail.endswith("_max"):
                pid, is_max = tail[:-4], True
            elif tail.endswith("_unlock"):
                pid, is_max = tail[:-7], False
            else:
                pid, is_max = tail, False
            pack = ev_map.get(pid) or {}
            label = pack.get("label") or pid
            if is_max:
                name = pack.get("label_max") or f"{label} + Max"
                price = pack.get("price_max") or 0
            else:
                name = label
                price = pack.get("price_unlock") or 0
        elif key in ALL_PACKAGE_MAP:
            name = ALL_PACKAGE_MAP[key]["label"]
            price = ALL_PACKAGE_MAP[key]["price"]
        elif key in ITEM_MAP:
            name = f"{ITEM_MAP[key]['label']} x{amount:,}" if isinstance(amount, int) else ITEM_MAP[key]["label"]
            price = (ITEM_PRICE.get(key) or {}).get(amount) or 0
        out.append({"name": name, "price": price})
    cat_ids = order.get("cat_ids") or []
    if cat_ids:
        out.append({"name": f"ปลดล็อคแมว {len(cat_ids)} ตัว", "price": 0})
    return out


@app.get("/api/payment/status/{order_id}")
def payment_status(order_id: str, items: int = 0):
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order")
    resp = {
        "order_id":   order_id,
        "status":     order["status"],
        "amount":     order["amount"],
        "expires_at": order["expires_at"],
    }
    resp["order_type"] = order.get("order_type", "bcsfe")
    resp["country"] = str(order.get("country") or "")   # ให้ฟอร์ม "ลองอีกครั้ง" เลือกเซิร์ฟเวอร์เดิมไว้ให้
    # รายการสินค้าสำหรับแสดงผล (เวลาเปิดจากเบราว์เซอร์อื่นที่ไม่มี bc_order_history ใน localStorage)
    # มีแค่ชื่อ/ราคา ไม่มี transfer code
    # ขอเฉพาะตอน ?items=1 — หน้าประวัติเรียก endpoint นี้ทุกออเดอร์พร้อมกัน ไม่ต้องการส่วนนี้
    # (event pack ต้องดึง event_packs จาก Supabase เพิ่ม ถ้าคำนวณทุกครั้งจะช้าลง)
    if items:
        resp["items_display"] = _items_display(order)
    if order["status"] == "done":
        if order.get("order_type") == "code_shop":
            stock = get_stock_by_order(order_id)
            if stock:
                resp["new_transfer_code"]     = stock.get("transfer_code")
                resp["new_confirmation_code"] = stock.get("confirmation_code")
        else:
            resp["new_transfer_code"]     = order.get("new_transfer_code")
            resp["new_confirmation_code"] = order.get("new_confirmation_code")
    return resp

@app.post("/api/order", response_model=OrderResponse, dependencies=ADMIN_ONLY)
async def place_order(order: OrderRequest):
    """
    รับ order จากลูกค้า โ’ รัน BCSFE โ’ ส่ง Transfer Code ใหม่กลับ
    """
    
    # ===== Validation =====
    if not order.transfer_code or not order.confirmation_code:
        raise HTTPException(
            status_code=400,
            detail="Transfer Code และ Confirmation Code ห้ามว่าง"
        )
    
    if not order.items or len(order.items) == 0:
        raise HTTPException(
            status_code=400,
            detail="ต้องเลือก item อย่างน้อย 1 ชิ้น"
        )
    
    # Validate แต่ละ item
    for item in order.items:
        if item.key in ALL_PACKAGE_MAP:
            continue  # all-package items bypass ITEM_MAP validation
        if item.key not in ITEM_MAP:
            raise HTTPException(
                status_code=400,
                detail=f"ไม่รู้จัก item: {item.key}"
            )
        
        cfg = ITEM_MAP[item.key]
        if item.amount <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"จำนวน {item.key} ต้องมากกว่า 0"
            )
        
        if item.amount > cfg["max"]:
            raise HTTPException(
                status_code=400,
                detail=f"{cfg['label']} เกินจำนวนสูงสุด ({cfg['max']})"
            )
    
    # Validate country
    if order.country not in COUNTRIES:
        raise HTTPException(
            status_code=400,
            detail=f"Country ไม่ถูกต้อง: {order.country}"
        )
    
    # ===== รัน BCSFE =====
    try:
        print(f"\n{'='*60}")
        print(f"[ORDER] เริ่มต้น order ใหม่")
        print(f"  Transfer Code: {order.transfer_code[:8]}...")
        print(f"  Country: {COUNTRIES[order.country]}")
        print(f"  Items: {len(order.items)} รายการ")
        print(f"{'='*60}\n")
        
        runner = BCSFERunner(
            transfer=order.transfer_code,
            confirm=order.confirmation_code,
            country=order.country,
        )
        
        # แปลง items เป็น list[dict]
        items_list = [{"key": i.key, "amount": i.amount} for i in order.items]
        
        # รัน
        result = await run_bcsfe(runner.run, items_list)
        
        if result["success"]:
            # สร้าง summary
            summary = [
                ItemSummary(
                    item=ITEM_MAP[i.key]["label"],
                    amount=i.amount
                )
                for i in order.items
            ]
            
            print(f"\n[ORDER] โ… สำเร็จ!")

            # บันทึก SAVE_DATA อัตโนมัติหลัง order สำเร็จ
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            backup_save(new_tc or order.transfer_code)

            return OrderResponse(
                success=True,
                new_transfer_code=new_tc,
                new_confirmation_code=codes.get("confirmation") if isinstance(codes, dict) else None,
                summary=summary,
            )
        else:
            print(f"\n[ORDER] โ ล้มเหลว: {result['error']}")
            raise HTTPException(
                status_code=500,
                detail=result["error"]
            )
    
    except HTTPException:
        raise
    except Exception as e:
        error_msg = f"เกิดข้อผิดพลาด: {str(e)}"
        print(f"\n[ORDER] โ {error_msg}")
        raise HTTPException(status_code=500, detail=error_msg)

# ============= TEST ROUTES =============

@app.get("/api/orders/list")
def list_orders():
    """ดึง orders ทั้งหมด"""
    try:
        # อ่านผ่าน _load_orders() ที่มี lock — อ่านตรงจากไฟล์ตอนที่ request อื่นกำลังเขียนอยู่ได้ไฟล์ไม่ครบ
        # (orders manager ขึ้นว่างเปล่า/ไม่ทราบสถานะ) สาเหตุเดียวกับหน้าประวัติ
        from payment import _load_orders
        orders_dict = _load_orders() or {}
        # --- โค้ดเดิม (อ่านตรงจากไฟล์ ไม่มี lock) ---
        # orders_dict = {}
        # if ORDER_DB.exists():
        #     import json
        #     with open(ORDER_DB, 'r', encoding='utf-8') as f:
        #         try:
        #             orders_dict = json.load(f)
        #         except:
        #             pass
        
        # Filter เฉพาะ top 20 orders ล่าสุด
        if orders_dict:
            items = list(orders_dict.items())
            items.sort(key=lambda x: x[1].get('created_at', ''), reverse=True)
            orders_dict = dict(items[:20])
        
        return {
            "success": True,
            "total": len(orders_dict),
            "orders": orders_dict
        }
    except Exception as e:
        print(f"[ERROR] list_orders: {e}")
        return {
            "success": False,
            "total": 0,
            "orders": {}
        }

@app.post("/api/payment/cancel/{order_id}")
def cancel_order(order_id: str):
    """ลูกค้ายกเลิก order เอง (ยังไม่ได้จ่าย)"""
    try:
        order = get_order(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="ไม่พบ order")
        if order["status"] not in ("pending",):
            raise HTTPException(status_code=400, detail="ยกเลิกได้เฉพาะ order ที่ยังรอชำระเงินเท่านั้น")
        update_order_status(order_id, "cancelled", {})
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/orders/my/{username}")
def my_orders(username: str):
    """ดึง orders ของ user คนนั้น จาก Supabase โดยตรง (sync ข้ามอุปกรณ์)"""
    try:
        with httpx.Client(timeout=8) as client:
            resp = client.get(
                f"{SUPABASE_URL}/rest/v1/orders",
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {SUPABASE_KEY}",
                },
                params={
                    "username": f"eq.{username}",
                    "order": "created_at.desc",
                    "limit": "30",
                    "select": "*",
                },
            )
        if resp.status_code != 200:
            return {"success": False, "orders": []}

        orders = resp.json()
        # ลบ qr_base64 ออก (ใหญ่เกิน + ไม่จำเป็น)
        for o in orders:
            o.pop("qr_base64", None)

        # ชื่อสินค้าสำหรับแสดงผล — เบราว์เซอร์อื่นไม่มี bc_order_history ใน localStorage
        # เลยแสดง key ดิบ (เช่น ev_sf_red_max) ดึง event_packs ครั้งเดียวใช้ทุกออเดอร์
        has_ev = any(str(i.get("key", "")).startswith("ev_") for o in orders for i in (o.get("items") or []))
        ev_map = _event_pack_names_map() if has_ev else {}
        for o in orders:
            o["display_items"] = _items_display(o, ev_map)

        return {"success": True, "orders": orders}
    except Exception as e:
        return {"success": False, "orders": []}

@app.post("/api/test/bcsfe", dependencies=ADMIN_ONLY)
async def test_bcsfe(request: TestBCSFERequest):
    """
    ทดสอบการเพิ่มของเข้าเกมผ่าน BCSFE โดยไม่ต้องผ่านระบบการจ่ายเงิน
    """
    try:
        transfer_code = request.transfer_code.strip()
        confirmation_code = request.confirmation_code.strip()
        item_key = request.item.strip()
        amount = request.amount
        sub_type = request.sub_type
        country = request.country
        
        # Validation
        if not transfer_code or not confirmation_code:
            return {
                "success": False,
                "error": "Transfer Code และ Confirmation Code ห้ามว่าง"
            }
        
        if not item_key or item_key not in ITEM_MAP:
            return {
                "success": False,
                "error": f"ไม่รู้จัก item: {item_key}"
            }
        
        if amount <= 0:
            return {
                "success": False,
                "error": f"จำนวนต้องมากกว่า 0"
            }
        
        cfg = ITEM_MAP[item_key]
        if amount > cfg["max"]:
            return {
                "success": False,
                "error": f"{cfg['label']} เกินจำนวนสูงสุด ({cfg['max']})"
            }
        
        if country not in COUNTRIES:
            return {
                "success": False,
                "error": f"Country ไม่ถูกต้อง: {country}"
            }
        
        print(f"\n{'='*60}")
        print(f"[TEST-BCSFE] ๐งช ทดสอบการเพิ่มของ")
        print(f"  Transfer Code: {transfer_code[:8]}...")
        print(f"  Item: {cfg['label']} x{amount}")
        print(f"  Country: {COUNTRIES[country]}")
        print(f"{'='*60}\n")
        
        # สร้าง items list
        items_list = [{"key": item_key, "amount": amount}]
        if sub_type:
            items_list[0]["sub_type"] = sub_type
        
        # รัน BCSFE
        runner = BCSFERunner(
            transfer=transfer_code,
            confirm=confirmation_code,
            country=country,
        )
        
        result = await run_bcsfe(runner.run, items_list)
        
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None

            # บันทึก SAVE_DATA
            backup_save(new_tc or transfer_code)

            # สร้าง summary
            summary = [
                {
                    "item": cfg["label"],
                    "amount": amount
                }
            ]

            print(f"[TEST-BCSFE] โ… สำเร็จ!")

            resp = {
                "success": True,
                "new_transfer_code": new_tc,
                "new_confirmation_code": new_cc,
                "summary": summary,
            }
            if result.get("customer_note"):
                resp["customer_note"] = result["customer_note"]
            return resp
        else:
            print(f"[TEST-BCSFE] โ ล้มเหลว: {result['error']}")
            latest = result.get("latest_transfer_code")
            return {
                "success": False,
                "error": result.get("error", "Unknown error"),
                "latest_transfer_code": latest,
            }

    except Exception as e:
        error_msg = f"เกิดข้อผิดพลาด: {str(e)}"
        print(f"[TEST-BCSFE] โ {error_msg}")
        return {
            "success": False,
            "error": error_msg
        }

@app.post("/api/test/bcsfe/batch", dependencies=ADMIN_ONLY)
async def test_bcsfe_batch(request: OrderRequest):
    """
    ทดสอบเพิ่มของหลายรายการในครั้งเดียว โ€” download ครั้งเดียว แก้ทุก item แล้ว upload ครั้งเดียว
    """
    try:
        transfer_code     = request.transfer_code.strip()
        confirmation_code = request.confirmation_code.strip()
        country           = request.country

        if not transfer_code or not confirmation_code:
            return {"success": False, "error": "Transfer Code และ Confirmation Code ห้ามว่าง"}
        if country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {country}"}
        if not request.items:
            return {"success": False, "error": "ไม่มี item ในรายการ"}

        items_list = []
        for item in request.items:
            if item.key not in ITEM_MAP:
                return {"success": False, "error": f"ไม่รู้จัก item: {item.key}"}
            cfg = ITEM_MAP[item.key]
            if item.amount <= 0 or item.amount > cfg["max"]:
                return {"success": False, "error": f"{cfg['label']} จำนวนไม่ถูกต้อง ({item.amount})"}
            entry = {"key": item.key, "amount": item.amount}
            if item.sub_type:
                entry["sub_type"] = item.sub_type
            items_list.append(entry)

        runner = BCSFERunner(transfer=transfer_code, confirm=confirmation_code, country=country)
        result = await run_bcsfe(runner.run, items_list)

        if result["success"]:
            codes  = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or transfer_code)
            summary = [{"item": ITEM_MAP[i["key"]]["label"], "amount": i["amount"]} for i in items_list]
            resp = {"success": True, "new_transfer_code": new_tc, "new_confirmation_code": new_cc, "summary": summary}
            if result.get("customer_note"):
                resp["customer_note"] = result["customer_note"]
            return resp
        else:
            latest = result.get("latest_transfer_code")
            return {"success": False, "error": result.get("error", "Unknown error"),
                    "latest_transfer_code": latest}

    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {str(e)}"}


@app.post("/api/unlock/characters", dependencies=ADMIN_ONLY)
async def unlock_characters(request: UnlockCharactersRequest):
    """ปลดล็อคตัวละครตาม cat_ids ผ่าน BCSFE"""
    try:
        transfer_code     = request.transfer_code.strip()
        confirmation_code = request.confirmation_code.strip()
        country           = request.country
        cat_ids           = request.cat_ids

        if not transfer_code or not confirmation_code:
            return {"success": False, "error": "Transfer Code และ Confirmation Code ห้ามว่าง"}
        if not cat_ids:
            return {"success": False, "error": "ต้องระบุ cat_ids อย่างน้อย 1 ตัว"}
        if country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {country}"}

        print(f"\n{'='*60}")
        print(f"[UNLOCK-CHARS] ๐ฑ ปลดล็อค {len(cat_ids)} ตัวละคร")
        print(f"  Transfer Code: {transfer_code[:8]}...")
        print(f"  Country: {COUNTRIES[country]}")
        print(f"  IDs: {str(cat_ids[:10])}{'...' if len(cat_ids) > 10 else ''}")
        print(f"{'='*60}\n")

        runner = BCSFERunner(
            transfer=transfer_code,
            confirm=confirmation_code,
            country=country,
        )
        result = await run_bcsfe(runner.run_unlock_characters, cat_ids)

        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or transfer_code)
            print(f"[UNLOCK-CHARS] โ… สำเร็จ!")
            return {
                "success": True,
                "new_transfer_code": new_tc,
                "new_confirmation_code": new_cc,
                "unlocked_count": len(cat_ids),
            }
        else:
            print(f"[UNLOCK-CHARS] โ ล้มเหลว: {result['error']}")
            return {"success": False, "error": result.get("error", "Unknown error")}

    except Exception as e:
        error_msg = f"เกิดข้อผิดพลาด: {str(e)}"
        print(f"[UNLOCK-CHARS] โ {error_msg}")
        return {"success": False, "error": error_msg}

@app.post("/api/upgrade/characters", dependencies=ADMIN_ONLY)
async def upgrade_characters(request: UnlockCharactersRequest):
    """อัพเกรดตัวละครถึง max level"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if not request.cat_ids:
            return {"success": False, "error": "ต้องระบุ cat_ids อย่างน้อย 1 ตัว"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[UPGRADE-CHARS] โฌ๏ธ upgrade {len(request.cat_ids)} ตัวละคร")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_upgrade_characters, request.cat_ids)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": len(request.cat_ids), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/upgrade/plus/characters", dependencies=ADMIN_ONLY)
async def upgrade_plus_characters(request: UnlockCharactersRequest):
    """อัพเกรดตัวละครถึง max level + max plus"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if not request.cat_ids:
            return {"success": False, "error": "ต้องระบุ cat_ids อย่างน้อย 1 ตัว"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[UPGRADE-PLUS] ⬆️ upgrade+plus {len(request.cat_ids)} ตัวละคร")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_upgrade_plus_characters, request.cat_ids)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": len(request.cat_ids), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/unlock/all", dependencies=ADMIN_ONLY)
async def unlock_all_characters(request: AllCatsRequest):
    """Unlock ทุกตัวละครในเกม"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[UNLOCK-ALL] ๐ฑ unlock all cats")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_unlock_all)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": result.get("count", 0), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/upgrade/all", dependencies=ADMIN_ONLY)
async def upgrade_all_characters(request: AllCatsRequest):
    """Upgrade base max ทุกตัวที่ unlock อยู่ในรหัส"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[UPGRADE-ALL] โฌ๏ธ upgrade all unlocked cats")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_upgrade_all_characters)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": result.get("count", 0), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/trueform/all", dependencies=ADMIN_ONLY)
async def trueform_all_characters(request: AllCatsRequest):
    """True Form ทุกตัวที่ลูกค้ามีอยู่แล้ว"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[TRUEFORM-ALL] โจ true form all unlocked cats")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_true_form_all)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": result.get("count", 0), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/ultraform/all", dependencies=ADMIN_ONLY)
async def ultraform_all_characters(request: AllCatsRequest):
    """Ultra Form ทุกตัวที่ลูกค้ามีอยู่แล้ว"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[ULTRAFORM-ALL] ๐’ฅ ultra form all unlocked cats")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_ultra_form_all)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": result.get("count", 0), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/talents/all", dependencies=ADMIN_ONLY)
async def talents_all_characters(request: AllCatsRequest):
    """Max Talents ทุกตัวที่ลูกค้ามีอยู่แล้ว"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[TALENTS-ALL] ๐ talents max all unlocked cats")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_talents_max_all)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": result.get("count", 0), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}






@app.post("/api/clear/story-chapters", dependencies=ADMIN_ONLY)
async def clear_story_chapters(request: ClearStoryChaptersRequest):
    """เคลียร์ด่าน Main Story ตาม chapter ที่ระบุ (1-9)"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        valid = [c for c in request.chapters if 1 <= c <= 9]
        if not valid:
            return {"success": False, "error": "chapters ต้องเป็นตัวเลข 1-9 อย่างน้อย 1 ตัว"}
        ca = max(1, min(request.clear_amount, 9999))
        print(f"\n[CLEAR-STORY] chapters={valid} x{ca}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_clear_story_chapters, valid, ca)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/clear/story-all", dependencies=ADMIN_ONLY)
async def clear_story_all(request: ClearStoryAllRequest):
    """เคลียร์ด่าน Main Story ทั้ง 9 chapters"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        ca = max(1, min(request.clear_amount, 9999))
        print(f"\n[CLEAR-STORY-ALL] all chapters x{ca}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_clear_story_all, ca)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/reset/story-chapters", dependencies=ADMIN_ONLY)
async def reset_story_chapters(request: ResetStoryChaptersRequest):
    """รีเซ็ตด่าน Main Story กลับเป็น 0 ตาม chapter ที่ระบุ"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        valid = [c for c in request.chapters if 1 <= c <= 9]
        if not valid:
            return {"success": False, "error": "chapters ต้องเป็นตัวเลข 1-9 อย่างน้อย 1 ตัว"}
        print(f"\n[RESET-STORY] chapters={valid}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_reset_story_chapters, valid)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/reset/story-all", dependencies=ADMIN_ONLY)
async def reset_story_all(request: ResetStoryAllRequest):
    """รีเซ็ตด่าน Main Story ทั้ง 9 chapters"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        print(f"\n[RESET-STORY-ALL] reset all chapters")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_reset_story_all)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/treasure/story-chapters", dependencies=ADMIN_ONLY)
async def set_treasure_chapters(request: SetTreasureChaptersRequest):
    """ตั้งค่า treasure สำหรับ story chapters ที่ระบุ"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        invalid = [c for c in request.chapters if c not in range(1, 10)]
        if invalid:
            return {"success": False, "error": f"Chapter ไม่ถูกต้อง: {invalid} (ต้องเป็น 1-9)"}
        tv = max(0, min(3, request.treasure_value))
        print(f"\n[TREASURE-CHAPTERS] chapters={request.chapters} value={tv}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_set_treasure_chapters, request.chapters, tv)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/treasure/story-all", dependencies=ADMIN_ONLY)
async def set_treasure_all(request: SetTreasureAllRequest):
    """ตั้งค่า treasure ทุก chapter (1-9)"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        tv = max(0, min(3, request.treasure_value))
        print(f"\n[TREASURE-ALL] value={tv}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_set_treasure_all, tv)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/outbreak/story-chapters", dependencies=ADMIN_ONLY)
async def clear_outbreak_chapters(request: ClearOutbreakChaptersRequest):
    """เคลียร์ zombie/outbreak สำหรับ story chapters ที่ระบุ"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        invalid = [c for c in request.chapters if c not in range(1, 10)]
        if invalid:
            return {"success": False, "error": f"Chapter ไม่ถูกต้อง: {invalid} (ต้องเป็น 1-9)"}
        print(f"\n[OUTBREAK-CHAPTERS] chapters={request.chapters}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_clear_outbreak_chapters, request.chapters)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/outbreak/story-all", dependencies=ADMIN_ONLY)
async def clear_outbreak_all(request: ClearOutbreakAllRequest):
    """เคลียร์ zombie/outbreak ทุก chapter (1-9)"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        print(f"\n[OUTBREAK-ALL] clear all outbreaks")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_clear_outbreak_all)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/aku", dependencies=ADMIN_ONLY)
async def aku_action(request: AkuRequest):
    """ปลดล็อค Aku Realm (#8) และ/หรือ เคลียร์ Aku Chapters (#11)"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        if not request.do_unlock and not request.do_chapters:
            return {"success": False, "error": "ต้องเลือกอย่างน้อย 1 action (do_unlock หรือ do_chapters)"}
        clear_amount = max(1, min(9999, request.clear_amount))
        print(f"\n[AKU] unlock={request.do_unlock} chapters={request.do_chapters} x{clear_amount}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_aku, request.do_unlock, request.do_chapters, clear_amount)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/legend/clear", dependencies=ADMIN_ONLY)
async def clear_legends(request: ClearLegendsRequest):
    """เคลียร์ Legend Stages (SoL/UL/ZL) ตาม legend_types ที่ระบุ พร้อม crown level"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        valid_types = {"sol", "ul", "zl"}
        invalid = [t for t in request.legend_types if t not in valid_types]
        if invalid:
            return {"success": False, "error": f"legend_types ไม่ถูกต้อง: {invalid} (ต้องเป็น sol, ul, zl)"}
        if not request.legend_types:
            return {"success": False, "error": "legend_types ห้ามว่าง"}
        max_crown = max(1, min(4, request.max_crown))
        clear_amount = max(1, min(9999, request.clear_amount))
        print(f"\n[LEGEND-CLEAR] types={request.legend_types} max_crown={max_crown} x{clear_amount}")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_clear_legends, request.legend_types, max_crown, clear_amount)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/dupe/save", dependencies=ADMIN_ONLY)
async def dupe_save(request: DupeSaveRequest):
    """Dupe save N ครั้ง"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        count = max(1, min(100, request.count))
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(lambda: runner.run_dupe_save(count))
        if result["success"]:
            return {"success": True, "codes": result.get("codes", []), "count": result.get("count", 0)}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}
@app.post("/api/dupe/save-fast", dependencies=ADMIN_ONLY)
async def dupe_save_fast(request: DupeSaveRequest):
    """Dupe save แบบไว — ทำหลายรหัสพร้อมกัน (ใช้ใน local เท่านั้น: ระหว่างรันจะล็อก BCSFE ทั้งก้อน)"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
        count   = max(1, min(1000, request.count))
        workers = max(1, min(8, request.workers))
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        pt_min = max(0.0, request.playtime_min_h)
        pt_max = max(pt_min, request.playtime_max_h)
        result = await run_bcsfe(lambda: runner.run_dupe_save_fast(count, workers, pt_min, pt_max))
        if result["success"]:
            return {"success": True, "codes": result.get("codes", []), "count": result.get("count", 0),
                    "failed": result.get("failed", 0), "seconds": result.get("seconds")}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/admin/unban/run")
async def admin_unban_run(request: UnbanRequest):
    """Unban tool (VPS): ใส่ order_id → TC จาก Supabase → หา backup local → สร้าง TC ใหม่"""
    import httpx, glob as _glob, os as _os

    try:
        # ── Auth ─────────────────────────────────────────────────────────────
        if not verify_admin_session(request.username, request.session_token):
            raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")

        # ── 1. หา TC — จาก transfer_code โดยตรง หรือจาก order_id ──────────
        headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}

        tc_old  = (request.transfer_code or "").strip()
        country = request.country or "1"

        if not tc_old:
            # ดึงจาก orders table
            if not request.order_id:
                return {"success": False, "error": "ต้องใส่ order_id หรือ transfer_code"}
            r = httpx.get(
                f"{SUPABASE_URL}/rest/v1/orders?order_id=eq.{request.order_id}&select=*",
                headers=headers, timeout=10
            )
            rows = r.json() if r.status_code == 200 else []
            if not rows:
                return {"success": False, "error": f"ไม่พบ order: {request.order_id}"}
            order = rows[0]
            tc_old  = (order.get("transfer_code") or "").strip()
            country = request.country or order.get("country", "1")
            if not tc_old:
                return {"success": False, "error": "order นี้ไม่มี transfer_code"}

        tc_prefix = tc_old[:8]   # 8 ตัวแรก → ตรงกับท้ายชื่อ backup

        # ── 2. ค้นหา backup ใน saves_backup/ (อ่านจาก local filesystem) ──────
        BACKUP_DIR = "saves_backup"  # relative path เดียวกับที่ runner.py ใช้
        pattern = _os.path.join(BACKUP_DIR, f"SAVE_*_{tc_prefix}")
        matches = _glob.glob(pattern)
        if not matches:
            return {
                "success": False,
                "error": (f"ไม่พบ backup สำหรับ TC prefix '{tc_prefix}' (8 ตัวแรก)\n"
                          f"ค้นที่: {BACKUP_DIR}/SAVE_*_{tc_prefix}")
            }

        # เลือกไฟล์ใหม่สุด (กรณีมีหลายไฟล์)
        backup_path = max(matches, key=_os.path.getmtime)
        backup_name = _os.path.basename(backup_path)

        # ── 3. อ่าน save bytes ───────────────────────────────────────────────
        with open(backup_path, "rb") as f:
            save_bytes = f.read()
        if not save_bytes:
            return {"success": False, "error": f"backup ว่างเปล่า: {backup_name}"}

        # ── 4. รัน unban (create_new_account + get_codes) ────────────────────
        runner = BCSFERunner(transfer=tc_old, confirm="00000000", country=country)
        result = await run_bcsfe(lambda: runner.run_unban_from_backup(save_bytes))

        if result["success"]:
            return {
                "success": True,
                "new_transfer_code":     result["new_transfer_code"],
                "new_confirmation_code": result["new_confirmation_code"],
                "inquiry_before":        result.get("inquiry_before", ""),
                "inquiry_after":         result.get("inquiry_after", ""),
                "backup_used":           backup_name,
                "tc_old":                tc_old,
            }
        return {"success": False, "error": result.get("error", "Unknown")}

    except HTTPException:
        raise
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/admin/remove-cheetah-unban")
async def admin_remove_cheetah_unban(request: RemoveCheetahUnbanRequest):
    """ลบแมว Cheetah (#673) + Unban: download fresh → remove cat → create_new_account + get_codes"""
    try:
        if not verify_admin_session(request.username, request.session_token):
            raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")

        tc = request.transfer_code.strip()
        cc = request.confirmation_code.strip()
        if not tc or not cc:
            return {"success": False, "error": "ต้องใส่ Transfer Code และ Confirmation Code"}

        runner = BCSFERunner(transfer=tc, confirm=cc, country=request.country)
        result = await run_bcsfe(lambda: runner.run_remove_cheetah_and_unban(cat_id=673))

        if result["success"]:
            return {
                "success":               True,
                "new_transfer_code":     result["new_transfer_code"],
                "new_confirmation_code": result["new_confirmation_code"],
                "inquiry_before":        result.get("inquiry_before", ""),
                "inquiry_after":         result.get("inquiry_after", ""),
                "cat_removed":           result.get("cat_removed", 673),
                "tc_old":                tc,
            }
        return {"success": False, "error": result.get("error", "Unknown")}

    except HTTPException:
        raise
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}

@app.post("/api/check/id", dependencies=ADMIN_ONLY)
async def check_id(request: CheckIDRequest):
    """ตรวจสอบรหัสหลายชุด — download + re-upload (ไม่แก้ไข) → ได้ TC ใหม่"""
    if request.country not in COUNTRIES:
        return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
    if not request.codes:
        return {"success": False, "error": "ไม่มีรหัสให้ตรวจ"}

    from pathlib import Path
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    from datetime import datetime as _dt
    ts = _dt.now().strftime("%Y%m%d_%H%M%S")
    batch_log_path = log_dir / f"api_log_{ts}_checkID_x{len(request.codes)}.txt"

    results = []
    with open(batch_log_path, "w", encoding="utf-8") as batch_log:
        batch_log.write("=" * 60 + "\n")
        batch_log.write(f"เวลา      : {_dt.now(TZ_THAI).strftime('%Y-%m-%d %H:%M:%S')}\n")
        batch_log.write(f"CheckID Batch: {len(request.codes)} รหัส\n")
        batch_log.write("=" * 60 + "\n\n")
        batch_log.flush()

        for i, entry in enumerate(request.codes):
            tc = entry.transfer_code.strip()
            cc = entry.confirmation_code.strip()
            batch_log.write(f"── รหัสที่ {i+1}/{len(request.codes)} ──────────────────────────\n")
            batch_log.flush()
            if not tc or not cc:
                results.append({"original_tc": tc, "valid": False, "error": "TC/CC ว่าง"})
                batch_log.write("❌ TC/CC ว่าง\n\n")
                batch_log.flush()
                continue
            runner = BCSFERunner(transfer=tc, confirm=cc, country=request.country, shared_log=batch_log)
            result = await run_bcsfe(runner.run_check_id)
            if result["success"]:
                codes = result.get("new_transfer_code", {})
                new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
                new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
                results.append({
                    "original_tc": tc,
                    "valid": True,
                    "new_tc": new_tc,
                    "new_cc": new_cc,
                    "inquiry_code": result.get("inquiry_code", "?"),
                })
            else:
                results.append({"original_tc": tc, "valid": False, "error": result.get("error", "ไม่ทราบสาเหตุ")})
            import asyncio; await asyncio.sleep(2)

        ok_count  = sum(1 for r in results if r["valid"])
        err_count = len(results) - ok_count
        batch_log.write("\n" + "=" * 60 + "\n")
        batch_log.write(f"สรุป: ✅ {ok_count} ใช้ได้  |  ❌ {err_count} ไม่ได้\n")

    return {"success": True, "results": results, "ok": ok_count, "error_count": err_count}


@app.post("/api/check/id-fast", dependencies=ADMIN_ONLY)
async def check_id_fast(request: CheckIDRequest):
    """checkID แบบไว — ตรวจหลายรหัสพร้อมกัน สูงสุด 1000 รหัส (ใช้ใน local เท่านั้น: ระหว่างรันจะล็อก BCSFE ทั้งก้อน)"""
    if request.country not in COUNTRIES:
        return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}
    if not request.codes:
        return {"success": False, "error": "ไม่มีรหัสให้ตรวจ"}
    if len(request.codes) > 1000:
        return {"success": False, "error": f"ใส่ได้สูงสุด 1000 รหัส (ส่งมา {len(request.codes)})"}
    workers = max(1, min(8, request.workers))

    import threading, time as _time
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from datetime import datetime as _dt
    from bcsfe import core
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    ts = _dt.now().strftime("%Y%m%d_%H%M%S")
    batch_log_path = log_dir / f"api_log_{ts}_checkIDfast_x{len(request.codes)}.txt"

    class _LockedLog:
        """ไฟล์ log ที่หลาย thread เขียนพร้อมกันได้ไม่ปนกันกลางบรรทัด"""
        def __init__(self, f):
            self._f, self._lock = f, threading.Lock()
        def write(self, s):
            with self._lock:
                self._f.write(s)
        def flush(self):
            with self._lock:
                self._f.flush()

    def _batch():
        t0 = _time.monotonic()
        core.core_data.init_data()
        with open(batch_log_path, "w", encoding="utf-8") as f:
            log = _LockedLog(f)
            log.write(f"CheckID แบบไว: {len(request.codes)} รหัส | พร้อมกัน {workers}\n")

            def _one(entry):
                tc = entry.transfer_code.strip()
                cc = entry.confirmation_code.strip()
                if not tc or not cc:
                    return {"original_tc": tc, "valid": False, "error": "TC/CC ว่าง"}
                r = BCSFERunner(transfer=tc, confirm=cc, country=request.country, shared_log=log).run_check_id_fast()
                if r["success"]:
                    codes = r["new_transfer_code"]
                    return {"original_tc": tc, "valid": True, "new_tc": codes["transfer"],
                            "new_cc": codes["confirmation"], "inquiry_code": r.get("inquiry_code", "?")}
                return {"original_tc": tc, "valid": False, "error": r.get("error", "ไม่ทราบสาเหตุ")}

            with ThreadPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(_one, request.codes))
            secs = round(_time.monotonic() - t0, 1)
            ok = sum(1 for r in results if r["valid"])
            log.write(f"\nสรุป: ✅ {ok} ใช้ได้  |  ❌ {len(results) - ok} ไม่ได้  |  {secs} วิ\n")
        return results, ok, secs

    results, ok_count, secs = await run_bcsfe(_batch)
    return {"success": True, "results": results, "ok": ok_count,
            "error_count": len(results) - ok_count, "seconds": secs}

@app.post("/api/trueform/characters", dependencies=ADMIN_ONLY)
async def trueform_characters(request: UnlockCharactersRequest):
    """True Form ตัวละคร"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if not request.cat_ids:
            return {"success": False, "error": "ต้องระบุ cat_ids อย่างน้อย 1 ตัว"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[TRUEFORM-CHARS] โจ true form {len(request.cat_ids)} ตัวละคร")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_true_form_characters, request.cat_ids)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": len(request.cat_ids), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/ultraform/characters", dependencies=ADMIN_ONLY)
async def ultraform_characters(request: UnlockCharactersRequest):
    """Ultra Form ตัวละคร (4th Form)"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if not request.cat_ids:
            return {"success": False, "error": "ต้องระบุ cat_ids อย่างน้อย 1 ตัว"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[ULTRAFORM-CHARS] ๐’ฅ ultra form {len(request.cat_ids)} ตัวละคร")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_ultra_form_characters, request.cat_ids)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": len(request.cat_ids), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


@app.post("/api/talents/characters", dependencies=ADMIN_ONLY)
async def talents_characters(request: UnlockCharactersRequest):
    """Max Talents ตัวละคร"""
    try:
        if not request.transfer_code.strip() or not request.confirmation_code.strip():
            return {"success": False, "error": "Transfer/Confirmation Code ห้ามว่าง"}
        if not request.cat_ids:
            return {"success": False, "error": "ต้องระบุ cat_ids อย่างน้อย 1 ตัว"}
        if request.country not in COUNTRIES:
            return {"success": False, "error": f"Country ไม่ถูกต้อง: {request.country}"}

        print(f"\n[TALENTS-CHARS] ๐ talents max {len(request.cat_ids)} ตัวละคร")
        runner = BCSFERunner(transfer=request.transfer_code.strip(),
                             confirm=request.confirmation_code.strip(),
                             country=request.country)
        result = await run_bcsfe(runner.run_talents_max_characters, request.cat_ids)
        if result["success"]:
            codes = result.get("new_transfer_code", {})
            new_tc = codes.get("transfer") if isinstance(codes, dict) else codes
            new_cc = codes.get("confirmation") if isinstance(codes, dict) else None
            backup_save(new_tc or request.transfer_code)
            return {"success": True, "new_transfer_code": new_tc,
                    "new_confirmation_code": new_cc, "count": len(request.cat_ids), "log": result.get("log", [])}
        return {"success": False, "error": result.get("error", "Unknown error")}
    except Exception as e:
        return {"success": False, "error": f"เกิดข้อผิดพลาด: {e}"}


# ============= Utility Routes =============

@app.get("/api/cat-image/{cat_id}")
async def cat_image(cat_id: int):
    """เสิร์ฟรูปแมวจาก disk cache หรือ fetch จาก wiki แล้วบันทึก"""
    cache_path = CAT_CACHE_DIR / f"{cat_id}.png"

    # disk hit โ’ เสิร์ฟทันที
    if cache_path.exists():
        return FileResponse(str(cache_path), media_type="image/png",
                            headers={"Cache-Control": "public, max-age=604800"})

    data = await _fetch_cat_image(cat_id)
    if data is None:
        raise HTTPException(status_code=404, detail="ไม่พบรูปแมว")

    return Response(data, media_type="image/png",
                    headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/cat-image/prewarm")
async def prewarm_cat_images():
    """เริ่ม background pre-download รูปที่ยังไม่มีใน cache"""
    asyncio.create_task(_prewarm_all())
    cached = sum(1 for f in CAT_CACHE_DIR.glob("*.png"))
    return {"message": "กำลัง pre-download รูปแมวทั้งหมดใน background", "already_cached": cached}


async def _prewarm_all():
    missing = [i for i in range(871) if not (CAT_CACHE_DIR / f"{i}.png").exists()]
    if not missing:
        print("[CAT-IMG] โ… Cache ครบทุกตัวแล้ว")
        return
    print(f"[CAT-IMG] ๐” Pre-warming {len(missing)} รูปที่ยังไม่มี cache...")
    await asyncio.gather(*[_fetch_cat_image(i) for i in missing], return_exceptions=True)
    cached = sum(1 for f in CAT_CACHE_DIR.glob("*.png"))
    print(f"[CAT-IMG] โ… Pre-warm เสร็จ โ€” cached {cached}/870")


@app.post("/api/payment/retry/{order_id}")
async def payment_retry(order_id: str, body: RetryRequest):
    """ลองใหม่ด้วย Transfer/Confirmation Code ใหม่ สำหรับ order ที่ BCSFE ล้มเหลว"""
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")

    if order["status"] not in ("bcsfe_failed", "paid"):
        raise HTTPException(
            status_code=400,
            detail=f"ไม่สามารถลองใหม่ได้ สถานะปัจจุบัน: {order['status']}"
        )

    retry_extra = {
        "transfer_code":     body.transfer_code,
        "confirmation_code": body.confirmation_code,
    }
    # เปลี่ยนเซิร์ฟเวอร์ได้ — ลูกค้าเลือกผิด (เช่น JP แทน EN) เดิมแก้ไม่ได้ ลองกี่รอบก็ไม่ผ่าน
    new_country = (body.country or "").strip()
    if new_country:
        if new_country not in COUNTRIES:
            raise HTTPException(status_code=400, detail="เซิร์ฟเวอร์ไม่ถูกต้อง")
        if new_country != str(order.get("country", "")):
            print(f"[RETRY] {order_id} เปลี่ยนเซิร์ฟเวอร์ {order.get('country')} -> {new_country}")
            order = {**order, "country": new_country}
            retry_extra["country"] = new_country
    update_order_status(order_id, "retrying", retry_extra)

    try:
        # ใช้ code ใหม่จาก retry form
        step_result = await run_bcsfe(_run_bcsfe_steps, order, body.transfer_code, body.confirmation_code)

        if not step_result["success"]:
            update_order_status(order_id, "bcsfe_failed", {"error": step_result["error"]})
            raise HTTPException(status_code=500, detail=step_result["error"])

        new_tc, new_cc = step_result["new_tc"], step_result["new_cc"]
        backup_save(new_tc or body.transfer_code)
        update_order_status(order_id, "done", {
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "done_at":               datetime.now(_tz.utc).isoformat(),
        })
        return {"success": True, "new_transfer_code": new_tc, "new_confirmation_code": new_cc,
                "summary": step_result["summary"]}

    except HTTPException:
        raise
    except Exception as e:
        # คืนสถานะเป็น bcsfe_failed ให้ลูกค้ากรอกรหัสใหม่ได้
        # (เดิมค้างเป็น "retrying" ตลอด -> กดลองใหม่แล้วโดนปฏิเสธ 400 ทุกครั้ง เช่น วางลิงก์ลงช่อง Transfer Code)
        update_order_status(order_id, "bcsfe_failed", {"error": f"เกิดข้อผิดพลาด: {e}"})
        raise HTTPException(status_code=500, detail=f"เกิดข้อผิดพลาด: {e}")


@app.get("/health")
def health_check():
    """ตรวจสอบสุขภาพ server"""
    return {"status": "ok"}

@app.get("/")
def root():
    return FileResponse("index.html")

@app.get("/{page}.html")
def serve_html(page: str):
    path = f"{page}.html"
    if Path(path).exists():
        return FileResponse(path)
    raise HTTPException(status_code=404, detail="Not found")

# Static files (CSS, JS, images) โ€” ต้อง mount หลัง API routes
app.mount("/assets", StaticFiles(directory=str(_BASE_DIR / "assets")), name="assets")
app.mount("/pictures", StaticFiles(directory=str(_BASE_DIR / "pictures")), name="pictures")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse("favicon.ico", media_type="image/x-icon")

# โ”€โ”€ serve HTML pages ผ่าน http:// เพื่อหลีกเลี่ยง file:// security errors โ”€โ”€
_HTML_PAGES = ["index","shop","characters","stages","orders","admin","login",
                "orders_manager","test_no_payment","shop-codes"]

@app.get("/{page}.html")
async def serve_html(page: str):
    if page not in _HTML_PAGES:
        raise HTTPException(status_code=404)
    return FileResponse(f"{page}.html", media_type="text/html")

@app.on_event("startup")
async def startup_prewarm():
    cached = sum(1 for _ in CAT_CACHE_DIR.glob("*.png"))
    print(f"[CAT-IMG] cache มีอยู่แล้ว {cached}/861 รูป")
    if cached < 861:
        asyncio.create_task(_prewarm_all())
    _cleanup_old_files()


def _cleanup_old_files(days: int = 30):
    from bcsfe import core as _bcsfe_core
    cutoff = datetime.now() - timedelta(days=days)
    deleted = 0
    for folder in [Path("saves_backup"), Path("logs")]:
        if not folder.exists():
            continue
        for f in folder.iterdir():
            if f.is_file() and datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                try:
                    f.unlink()
                    deleted += 1
                except Exception:
                    pass
    bcsfe_saves = Path(str(_bcsfe_core.SaveFile.get_saves_path()))
    if bcsfe_saves.exists():
        for f in bcsfe_saves.iterdir():
            if f.is_file() and f.name.startswith("SAVE_DATA_") and datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                try:
                    f.unlink()
                    deleted += 1
                except Exception:
                    pass
    print(f"[CLEANUP] ลบไฟล์เก่ากว่า {days} วัน: {deleted} ไฟล์")


# ============= Main =============

# ══════════════════════════════════════════
# CODE SHOP ROUTES
# ══════════════════════════════════════════

@app.get("/api/code-shop/products")
def api_code_shop_products():
    return {"products": get_code_products()}


@app.post("/api/code-shop/buy")
async def api_code_shop_buy(body: CodeShopBuyRequest):
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อนซื้อ")

    product = get_code_product(body.product_id)
    if not product or not product.get("is_active"):
        raise HTTPException(status_code=404, detail="ไม่พบสินค้า")

    stock = get_available_stock(body.product_id)
    if not stock:
        raise HTTPException(status_code=400, detail="สินค้าหมดสต๊อกแล้ว")

    order = create_code_shop_order(body.product_id, stock["id"], body.username, promo_price(product["price"]),
                                   body.payment_method)
    # order = create_code_shop_order(body.product_id, stock["id"], body.username, product["price"],
    #                                body.payment_method)

    if not reserve_stock(stock["id"], body.username, order["order_id"]):
        update_order_status(order["order_id"], "cancelled")
        raise HTTPException(status_code=400, detail="สินค้าถูกจองโดยคนอื่นพอดี กรุณาลองใหม่")

    resp = {
        "order_id":      order["order_id"],
        "amount":        order["amount"],
        "base_amount":   order["base_amount"],
        "truemoney_fee": order.get("truemoney_fee", 0),
        "qr_base64":     order.get("qr_base64"),
        "expires_at":    order["expires_at"],
        "payment_method": order["payment_method"],
    }
    if order["payment_method"] == "truemoney":
        resp["truemoney_id"] = TRUEMONEY_ID
    return resp


@app.post("/api/code-shop/cancel/{order_id}")
def api_code_shop_cancel(order_id: str, username: str = Query(None)):
    order = get_order(order_id)
    if not order:
        return {"success": True}
    if order.get("order_type") != "code_shop":
        return {"success": True}
    if order.get("status") in ("done", "cancelled", "expired"):
        return {"success": True}
    stock_id = order.get("stock_id", "")
    if stock_id:
        release_stock(stock_id)
    update_order_status(order_id, "cancelled")
    print(f"[CODE-SHOP] ❌ order {order_id} ยกเลิกโดย {username}")
    return {"success": True}


@app.post("/api/code-shop/verify/{order_id}")
async def api_code_shop_verify(order_id: str, slip: UploadFile = File(...)):
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")
    if order.get("order_type") != "code_shop":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")

    stock_id = order.get("stock_id", "")

    if is_order_expired(order):
        if stock_id:
            release_stock(stock_id)
        update_order_status(order_id, "expired")
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาซื้อใหม่")

    if order["status"] == "done":
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")

    slip_bytes = await slip.read()
    slip_result = await verify_slip(slip_bytes, order_id)
    if not slip_result["success"]:
        raise HTTPException(status_code=400, detail=slip_result["reason"])

    transaction_id = slip_result.get("transaction_id", "")

    stock = get_stock_by_order(order_id)
    if not stock:
        raise HTTPException(status_code=500, detail="ไม่พบรหัสที่จอง กรุณาติดต่อ admin")

    mark_stock_sold(stock_id)
    mark_slip_used(transaction_id)
    update_order_status(order_id, "done", {
        "done_at":        datetime.now(_tz.utc).isoformat(),
        "transaction_id": transaction_id,
    })

    surplus = slip_result.get("surplus", 0)
    if surplus > 0 and order.get("username"):
        credit_wallet(order["username"], surplus)
    print(f"[CODE-SHOP] ✅ order {order_id} ส่งรหัสให้ {order.get('username')}")
    return {
        "success":           True,
        "transfer_code":     stock["transfer_code"],
        "confirmation_code": stock["confirmation_code"],
        "wallet_credited":   surplus if surplus > 0 else None,
    }


@app.post("/api/code-shop/verify-voucher/{order_id}")
async def api_code_shop_verify_voucher(order_id: str, body: VoucherRedeemRequest):
    """verify TrueWallet ซองอั่งเป่า สำหรับ code shop"""
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")
    if order.get("order_type") != "code_shop":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")
    if order.get("payment_method") != "truemoney":
        raise HTTPException(status_code=400, detail="order นี้ไม่ใช่ TrueWallet")

    stock_id = order.get("stock_id", "")

    if is_order_expired(order):
        if stock_id:
            release_stock(stock_id)
        update_order_status(order_id, "expired")
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาซื้อใหม่")

    if order["status"] == "done":
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")

    voucher_result = await redeem_truemoney_voucher(body.voucher_code, order_id)
    if voucher_result.get("insufficient"):
        return {
            "success":      False,
            "insufficient": True,
            "credited":     voucher_result.get("credited", 0),
            "remaining":    voucher_result.get("remaining", 0),
            "reason":       voucher_result.get("reason", ""),
        }
    if not voucher_result["success"]:
        raise HTTPException(status_code=400, detail=voucher_result["reason"])

    transaction_id = voucher_result.get("transaction_id", "")

    # Credit surplus ทันทีหลัง redeem ซองสำเร็จ
    surplus = voucher_result.get("surplus", 0)
    if surplus > 0 and order.get("username"):
        credit_wallet(order["username"], surplus)
        print(f"[CODE-SHOP] surplus ฿{surplus} → wallet ของ {order.get('username')}")

    # บันทึกก่อนว่าเงินเข้าแล้ว เผื่อ step ถัดไปพัง admin จะได้รู้
    update_order_status(order_id, "paid", {
        "transaction_id": transaction_id,
        "paid_at":        datetime.now(_tz.utc).isoformat(),
    })
    print(f"[CODE-SHOP] 💰 TrueWallet paid order {order_id} txn={transaction_id}")

    stock = get_stock_by_order(order_id)
    if not stock:
        print(f"[CODE-SHOP] ❌ ไม่พบ stock สำหรับ order {order_id} — เงินเข้าแล้ว txn={transaction_id}")
        raise HTTPException(status_code=500, detail="ระบบมีปัญหา กรุณาติดต่อ admin พร้อมแจ้ง Order ID")

    mark_stock_sold(stock_id)
    update_order_status(order_id, "done", {
        "done_at":        datetime.now(_tz.utc).isoformat(),
        "transaction_id": transaction_id,
    })

    if surplus > 0 and order.get("username"):
        credit_wallet(order["username"], surplus)
    print(f"[CODE-SHOP] ✅ TrueWallet order {order_id} ส่งรหัสให้ {order.get('username')}")
    return {
        "success":           True,
        "transfer_code":     stock["transfer_code"],
        "confirmation_code": stock["confirmation_code"],
        "wallet_credited":   surplus if surplus > 0 else None,
    }


@app.get("/api/code-shop/my-purchases")
def api_my_purchases(username: str, session_token: str):
    if not verify_loyalty_session(username, session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    purchases = get_user_code_purchases(username)
    return {"purchases": purchases}


# ── Admin routes ──

@app.get("/api/admin/revenue")
def api_admin_revenue(year: int, month: int):
    if month < 1 or month > 12:
        raise HTTPException(status_code=400, detail="month ต้องอยู่ระหว่าง 1-12")
    return get_monthly_revenue(year, month)


@app.get("/api/admin/revenue/daily")
def api_admin_revenue_daily(year: int, month: int, day: int):
    if month < 1 or month > 12:
        raise HTTPException(status_code=400, detail="month ต้องอยู่ระหว่าง 1-12")
    if day < 1 or day > 31:
        raise HTTPException(status_code=400, detail="day ต้องอยู่ระหว่าง 1-31")
    return get_daily_revenue(year, month, day)


# ── สถิติคนเข้าเว็บจาก nginx log (แยกว่ามาจากโฆษณาหรือเข้าเอง) ───────────────
# Facebook ต่อท้าย URL ด้วย fbclid / utm_* ตอนคนกดโฆษณา เลยนับแยกได้
# log เก็บย้อนหลัง 14 วัน (logrotate daily rotate 14) เกินกว่านั้นดูไม่ได้
_NGINX_LOG_DIR = Path("/var/log/nginx")
_TRAFFIC_CACHE: dict = {}          # {days: (เวลาที่ดึง, ผลลัพธ์)}
_TRAFFIC_CACHE_SEC = 300           # อ่าน log ใหม่ทุก 5 นาที (ไฟล์ใหญ่ ไม่ควรอ่านทุกครั้ง)
_LOG_LINE_RE = _re.compile(r'^(\S+) \S+ \S+ \[([^:]+):\d\d:\d\d:\d\d [^\]]*\] "(?:GET|POST) ([^ "]*)')
_MONTHS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
           "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}


def _parse_nginx_traffic(days: int) -> dict:
    """อ่าน access.log ทั้งหมด นับผู้เข้าชมรายวัน + แยกตามแคมเปญโฆษณา"""
    from payment import TZ_THAI
    today = datetime.now(TZ_THAI).date()
    oldest = today - timedelta(days=days - 1)
    per_day: dict = {}        # "YYYY-MM-DD" -> {"ips":set, "ad_ips":set, "hits":int, "ad_hits":int}
    campaigns: dict = {}      # campaign id -> {"hits":int, "ips":set}

    files = sorted(_NGINX_LOG_DIR.glob("access.log*")) if _NGINX_LOG_DIR.is_dir() else []
    for f in files:
        try:
            opener = gzip.open if f.suffix == ".gz" else open
            with opener(f, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = _LOG_LINE_RE.match(line)
                    if not m:
                        continue
                    ip, d, url = m.group(1), m.group(2), m.group(3)
                    try:
                        dd, mon, yy = d.split("/")
                        key_date = date(int(yy), _MONTHS[mon], int(dd))
                    except Exception:
                        continue
                    if key_date < oldest or key_date > today:
                        continue
                    key = key_date.isoformat()
                    day = per_day.setdefault(key, {"ips": set(), "ad_ips": set(), "hits": 0, "ad_hits": 0})
                    day["hits"] += 1
                    day["ips"].add(ip)
                    if "fbclid=" in url or "utm_source=" in url:
                        day["ad_hits"] += 1
                        day["ad_ips"].add(ip)
                        cm = _re.search(r"utm_campaign=([^&\s]+)", url)
                        if cm:
                            c = campaigns.setdefault(cm.group(1)[:40], {"hits": 0, "ips": set()})
                            c["hits"] += 1
                            c["ips"].add(ip)
        except Exception as e:
            print(f"[TRAFFIC] อ่าน {f} ไม่ได้: {e}")

    out_days = []
    for i in range(days):
        d = oldest + timedelta(days=i)
        v = per_day.get(d.isoformat()) or {"ips": set(), "ad_ips": set(), "hits": 0, "ad_hits": 0}
        out_days.append({
            "date": d.isoformat(),
            "visitors": len(v["ips"]),
            "ad_visitors": len(v["ad_ips"]),
            "direct_visitors": len(v["ips"] - v["ad_ips"]),
            "pageviews": v["hits"],
            "ad_pageviews": v["ad_hits"],
        })
    top = sorted(campaigns.items(), key=lambda kv: -len(kv[1]["ips"]))[:10]
    return {
        "days": out_days,
        "campaigns": [{"campaign": k, "visitors": len(v["ips"]), "clicks": v["hits"]} for k, v in top],
        "log_days_available": len(per_day),
        "note": "log เก็บย้อนหลัง 14 วัน" if not files else "",
    }


@app.get("/api/admin/traffic")
def api_admin_traffic(days: int = 14, username: str = "", session_token: str = ""):
    """คนเข้าเว็บรายวัน + แยกว่ามาจากโฆษณา Facebook หรือเข้าเอง (admin เท่านั้น)"""
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    if days < 1 or days > 31:
        raise HTTPException(status_code=400, detail="days ต้องอยู่ระหว่าง 1-31")
    cached = _TRAFFIC_CACHE.get(days)
    if cached and (time.time() - cached[0]) < _TRAFFIC_CACHE_SEC:
        return cached[1]
    result = _parse_nginx_traffic(days)
    _TRAFFIC_CACHE[days] = (time.time(), result)
    return result


@app.get("/api/admin/revenue/days")
def api_admin_revenue_days(year: int, month: int, day: int, days: int = 30, orders: int = 0):
    """ยอดรายวันหลายวันในการเรียกครั้งเดียว — ใช้กับกราฟ 7/14/30 วัน และสรุปรายเดือน"""
    if days < 1 or days > 62:
        raise HTTPException(status_code=400, detail="days ต้องอยู่ระหว่าง 1-62")
    from payment import get_revenue_days
    try:
        return get_revenue_days(year, month, day, days, include_orders=bool(orders))
    except ValueError:
        raise HTTPException(status_code=400, detail="วันที่ไม่ถูกต้อง")
    except Exception as e:
        print(f"[REVENUE] days error: {e}")
        raise HTTPException(status_code=502, detail="ดึงข้อมูลยอดขายไม่สำเร็จ ลองใหม่อีกครั้ง")


@app.get("/api/admin/revenue/daily-detail")
def api_admin_revenue_daily_detail(year: int, month: int, day: int, username: str = "", session_token: str = ""):
    """รายการขายทุกบิลของวันนั้น พร้อมชื่อสินค้า — ใช้หน้า sales_report.html (admin เท่านั้น)
    กรองเหมือนสรุปยอดรายวัน: ไม่นับ topup / บัญชี admin / บัญชีทดสอบ / ออเดอร์ไม่มี username
    อ่านอย่างเดียว ไม่แตะระบบให้ของ/คิดเงิน"""
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    from payment import _supabase_get_all, _sh, TZ_THAI
    try:
        start = datetime(year, month, day, tzinfo=TZ_THAI)
    except ValueError:
        raise HTTPException(status_code=400, detail="วันที่ไม่ถูกต้อง")
    end = start + timedelta(days=1)
    with httpx.Client(timeout=20) as client:
        admin_resp = client.get(f"{SUPABASE_URL}/rest/v1/profiles",
                                params={"is_admin": "eq.true", "select": "username"}, headers=_sh())
        admins = {p["username"] for p in admin_resp.json()} if admin_resp.status_code == 200 else set()
        rows = _supabase_get_all(client, "orders", {
            "status": "eq.done",
            "created_at": [f"gte.{start.isoformat()}", f"lt.{end.isoformat()}"],
            "or": "(order_type.is.null,order_type.neq.topup)",
            "select": "order_id,username,items,cat_ids,amount,base_amount,payment_method,order_type,created_at",
        })
    rows = [o for o in rows if o.get("username") and o["username"] not in admins
            and o["username"] not in {"test", "mod"}]
    ev_map = _event_pack_names_map() if any(
        str(i.get("key", "")).startswith("ev_") for o in rows for i in (o.get("items") or [])) else {}
    out = []
    for o in rows:
        amt = o.get("base_amount") if o.get("base_amount") is not None else (o.get("amount") or 0)
        if o.get("order_type") == "stages":
            names = "ปลดล็อคด่าน"
        else:
            names = " + ".join(i["name"] for i in _items_display(o, ev_map)) or "-"
        out.append({"time": (o.get("created_at") or "")[11:19], "order_id": o["order_id"],
                    "username": o["username"], "items": names, "amount": amt,
                    "method": o.get("payment_method") or ""})
    out.sort(key=lambda x: x["time"])
    return {"date": start.strftime("%Y-%m-%d"), "total": sum(x["amount"] for x in out),
            "count": len(out), "customers": len({x["username"] for x in out}), "orders": out}


@app.get("/api/admin/cr/orders")
def api_cr_admin_orders():
    from payment import _load_cr_orders
    EXCLUDE = {"test", "mod"}
    orders = _load_cr_orders()
    items = [(k, v) for k, v in orders.items()
             if v.get("username") not in EXCLUDE]
    items.sort(key=lambda x: x[1].get("created_at", ""), reverse=True)
    return {"orders": [v for _, v in items[:100]]}


@app.get("/api/admin/cr/revenue")
def api_cr_admin_revenue(year: int, month: int):
    if month < 1 or month > 12:
        raise HTTPException(status_code=400, detail="month ต้องอยู่ระหว่าง 1-12")
    return get_cr_monthly_revenue(year, month)


@app.get("/api/admin/cr/revenue/daily")
def api_cr_admin_revenue_daily(year: int, month: int, day: int):
    if month < 1 or month > 12:
        raise HTTPException(status_code=400, detail="month ต้องอยู่ระหว่าง 1-12")
    if day < 1 or day > 31:
        raise HTTPException(status_code=400, detail="day ต้องอยู่ระหว่าง 1-31")
    return get_cr_daily_revenue(year, month, day)


@app.get("/api/admin/code-shop/products")
def api_admin_products(username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    return {"products": get_all_code_products()}


@app.post("/api/admin/code-shop/products")
def api_admin_add_product(body: AdminProductRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    product = add_code_product(body.name, body.description, body.images, body.price,
                                body.name_en, body.description_en)
    if not product:
        raise HTTPException(status_code=500, detail="เพิ่มสินค้าไม่ได้")
    return {"success": True, "product": product}


@app.patch("/api/admin/code-shop/products/{product_id}")
def api_admin_toggle_product(product_id: str, body: AdminToggleRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    toggle_code_product(product_id, body.is_active)
    return {"success": True}


@app.put("/api/admin/code-shop/products/{product_id}")
def api_admin_edit_product(product_id: str, body: AdminEditProductRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    ok = update_code_product(product_id, body.name, body.description, body.price,
                              body.name_en, body.description_en)
    if not ok:
        raise HTTPException(status_code=500, detail="แก้ไขสินค้าไม่ได้")
    return {"success": True}


@app.delete("/api/admin/code-shop/products/{product_id}")
def api_admin_delete_product(product_id: str, username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    delete_code_product(product_id)
    return {"success": True}


@app.get("/api/admin/code-shop/products/{product_id}/stock")
def api_admin_get_stock(product_id: str, username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    return {"stock": get_product_stock(product_id)}


@app.post("/api/admin/code-shop/stock")
def api_admin_add_stock(body: AdminStockRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    item = add_code_stock(body.product_id, body.transfer_code, body.confirmation_code, body.inquiry_code)
    if not item:
        raise HTTPException(status_code=500, detail="เพิ่ม stock ไม่ได้")
    return {"success": True, "stock": item}


@app.delete("/api/admin/code-shop/stock/{stock_id}")
def api_admin_delete_stock(stock_id: str, username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    delete_code_stock(stock_id)
    return {"success": True}


@app.get("/api/admin/code-shop/images")
def api_admin_list_images(username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    folder = _BASE_DIR / "pictures" / "codeshop"
    if not folder.exists():
        return {"images": []}
    try:
        exts = {".png", ".jpg", ".jpeg", ".webp"}
        names = []
        for f in folder.iterdir():
            try:
                name = f.name
                if Path(name).suffix.lower() in exts:
                    names.append(name)
            except Exception:
                pass
        return {"images": sorted(names)}
    except Exception:
        return {"images": []}


@app.get("/api/cr/products")
def api_cr_products():
    return {"products": get_cr_products()}


@app.post("/api/cr/buy")
async def api_cr_buy(body: CRBuyRequest):
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อนซื้อ")
    product = get_cr_product(body.product_id)
    if not product or not product.get("is_active"):
        raise HTTPException(status_code=404, detail="ไม่พบสินค้า")
    qty = max(1, min(int(body.quantity or 1), 10))
    stocks = get_available_cr_stock_bulk(body.product_id, qty)
    if len(stocks) < qty:
        raise HTTPException(status_code=400, detail=f"สต๊อกไม่พอ (มีแค่ {len(stocks)} ชิ้น)")
    stock_ids = [s["id"] for s in stocks]
    order = create_cr_order(body.product_id, stock_ids, body.username, product["price"],
                            body.payment_method, quantity=qty)
    if not reserve_cr_stock_bulk(stock_ids, body.username, order["order_id"]):
        update_cr_order_status(order["order_id"], "cancelled")
        raise HTTPException(status_code=400, detail="สินค้าถูกจองโดยคนอื่นพอดี กรุณาลองใหม่")
    resp = {
        "order_id":       order["order_id"],
        "amount":         order["amount"],
        "base_amount":    order.get("base_amount", order["amount"]),
        "truemoney_fee":  order.get("truemoney_fee", 0),
        "quantity":       qty,
        "expires_at":     order["expires_at"],
        "payment_method": order["payment_method"],
        "product_name":   product.get("name", ""),
    }
    if body.payment_method == "promptpay":
        resp["qr_base64"] = order.get("qr_base64")
    if body.payment_method == "truemoney":
        resp["truemoney_id"] = TRUEMONEY_ID
    resp["wallet_balance"] = get_wallet_balance(body.username)
    return resp


@app.post("/api/cr/cancel/{order_id}")
def api_cr_cancel(order_id: str, username: str = Query(None)):
    order = get_cr_order(order_id)
    if not order:
        return {"success": True}
    if order.get("status") in ("done", "cancelled", "expired"):
        return {"success": True}
    stock_ids = order.get("stock_ids") or []
    if not stock_ids:
        sid = order.get("stock_id", "")
        if sid:
            stock_ids = [sid]
    if stock_ids:
        release_cr_stock_bulk(stock_ids)
    update_cr_order_status(order_id, "cancelled")
    return {"success": True}


@app.post("/api/cr/verify/{order_id}")
async def api_cr_verify(order_id: str, slip: UploadFile = File(...)):
    order = get_cr_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")
    if order.get("order_type") != "cr_shop":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")
    slip_bytes = await slip.read()
    result = await verify_cr_slip(slip_bytes, order_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("reason", "verify ไม่สำเร็จ"))
    stocks = get_cr_stocks_by_order(order_id)
    if not stocks:
        raise HTTPException(status_code=500, detail="ไม่พบ license key ที่จอง กรุณาติดต่อ admin")
    mark_cr_stock_sold_bulk([s["id"] for s in stocks])
    update_cr_order_status(order_id, "done", {"done_at": datetime.now(_tz.utc).isoformat()})
    product = get_cr_product(order.get("product_id", "")) or {}
    keys = [s["license_key"] for s in stocks]
    print(f"[CR] ✅ slip order {order_id} ส่ง {len(keys)} license key ให้ {order.get('username')}")
    return {
        "success":        True,
        "license_key":    keys[0],
        "license_keys":   keys,
        "download_url":   product.get("download_url", ""),
    }


@app.post("/api/cr/verify-voucher/{order_id}")
async def api_cr_verify_voucher(order_id: str, body: VoucherRedeemRequest):
    order = get_cr_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")
    if order.get("order_type") != "cr_shop":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")
    voucher_result = await redeem_truemoney_voucher_cr(body.voucher_code, order_id)
    surplus = voucher_result.get("surplus", 0)
    if surplus > 0 and order.get("username"):
        credit_wallet(order["username"], surplus)
        print(f"[CR-ANGPAO] surplus ฿{surplus} → wallet ของ {order.get('username')}")
    if not voucher_result.get("success"):
        return voucher_result
    stocks = get_cr_stocks_by_order(order_id)
    if not stocks:
        raise HTTPException(status_code=500, detail="ไม่พบ license key ที่จอง กรุณาติดต่อ admin")
    mark_cr_stock_sold_bulk([s["id"] for s in stocks])
    update_cr_order_status(order_id, "done", {"done_at": datetime.now(_tz.utc).isoformat()})
    product = get_cr_product(order.get("product_id", "")) or {}
    keys = [s["license_key"] for s in stocks]
    print(f"[CR] ✅ TrueWallet order {order_id} ส่ง {len(keys)} license key ให้ {order.get('username')}")
    return {
        "success":         True,
        "license_key":     keys[0],
        "license_keys":    keys,
        "download_url":    product.get("download_url", ""),
        "wallet_credited": surplus if surplus > 0 else None,
    }


@app.post("/api/cr/pay-wallet/{order_id}")
async def api_cr_pay_wallet(order_id: str, body: WalletPayRequest):
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    order = get_cr_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order")
    if order.get("order_type") != "cr_shop":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")
    if order["status"] == "done":
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")
    if is_order_expired(order):
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาซื้อใหม่")
    amount = int(order.get("amount", 0))
    balance = get_wallet_balance(body.username)
    if balance < amount:
        raise HTTPException(status_code=400, detail=f"ยอดเงินไม่พอ (มี ฿{balance} ต้องใช้ ฿{amount})")
    stocks = get_cr_stocks_by_order(order_id)
    if not stocks:
        raise HTTPException(status_code=500, detail="ไม่พบ license key ที่จอง กรุณาติดต่อ admin")
    if not deduct_wallet(body.username, amount):
        raise HTTPException(status_code=400, detail="หักเงินไม่สำเร็จ กรุณาลองใหม่")
    mark_cr_stock_sold_bulk([s["id"] for s in stocks])
    update_cr_order_status(order_id, "done", {
        "done_at": datetime.now(_tz.utc).isoformat(),
        "payment_method": "wallet",
    })
    product = get_cr_product(order.get("product_id", "")) or {}
    keys = [s["license_key"] for s in stocks]
    print(f"[CR] ✅ wallet order {order_id} ส่ง {len(keys)} license key ให้ {body.username}")
    return {
        "success":      True,
        "license_key":  keys[0],
        "license_keys": keys,
        "download_url": product.get("download_url", ""),
    }


@app.get("/api/cr/my-purchases")
def api_cr_my_purchases(username: str, session_token: str):
    if not verify_loyalty_session(username, session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    return {"purchases": get_user_cr_purchases(username)}


# ── CR Admin Routes ──

@app.get("/api/admin/cr/products")
def api_admin_cr_products(username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    return {"products": get_all_cr_products()}


@app.post("/api/admin/cr/products")
def api_admin_cr_add_product(body: CRAdminProductRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    product = add_cr_product(body.name, body.description, body.license_type, body.duration,
                             body.price, body.download_url, body.name_en, body.description_en)
    if not product:
        raise HTTPException(status_code=500, detail="เพิ่มสินค้าไม่ได้")
    return {"success": True, "product": product}


@app.put("/api/admin/cr/products/{product_id}")
def api_admin_cr_edit_product(product_id: str, body: CRAdminEditProductRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    ok = update_cr_product(product_id, body.name, body.description, body.price,
                           body.download_url, body.name_en, body.description_en)
    if not ok:
        raise HTTPException(status_code=500, detail="แก้ไขสินค้าไม่ได้")
    return {"success": True}


@app.patch("/api/admin/cr/products/{product_id}")
def api_admin_cr_toggle_product(product_id: str, body: AdminToggleRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    toggle_cr_product(product_id, body.is_active)
    return {"success": True}


@app.delete("/api/admin/cr/products/{product_id}")
def api_admin_cr_delete_product(product_id: str, username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    delete_cr_product(product_id)
    return {"success": True}


@app.get("/api/admin/cr/products/{product_id}/stock")
def api_admin_cr_get_stock(product_id: str, username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    return {"stock": get_cr_product_stock(product_id)}


@app.post("/api/admin/cr/stock")
def api_admin_cr_add_stock(body: CRAdminStockRequest):
    if not verify_admin_session(body.username, body.session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    item = add_cr_stock(body.product_id, body.license_key)
    if not item:
        raise HTTPException(status_code=500, detail="เพิ่ม license key ไม่ได้")
    return {"success": True, "stock": item}


@app.delete("/api/admin/cr/stock/{stock_id}")
def api_admin_cr_delete_stock(stock_id: str, username: str, session_token: str):
    if not verify_admin_session(username, session_token):
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์ admin")
    delete_cr_stock(stock_id)
    return {"success": True}


@app.get("/sitemap.xml")
def sitemap():
    from fastapi.responses import Response
    content = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://battlecatpromax.cloud/index.html</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>
  <url><loc>https://battlecatpromax.cloud/shop.html</loc><changefreq>weekly</changefreq><priority>0.9</priority></url>
  <url><loc>https://battlecatpromax.cloud/shop-codes.html</loc><changefreq>weekly</changefreq><priority>0.8</priority></url>
  <url><loc>https://battlecatpromax.cloud/characters.html</loc><changefreq>weekly</changefreq><priority>0.8</priority></url>
  <url><loc>https://battlecatpromax.cloud/stages.html</loc><changefreq>weekly</changefreq><priority>0.7</priority></url>
  <url><loc>https://battlecatpromax.cloud/orders.html</loc><changefreq>monthly</changefreq><priority>0.5</priority></url>
  <url><loc>https://battlecatpromax.cloud/loyalty.html</loc><changefreq>monthly</changefreq><priority>0.5</priority></url>
  <url><loc>https://battlecatpromax.cloud/login.html</loc><changefreq>monthly</changefreq><priority>0.4</priority></url>
</urlset>"""
    return Response(content, media_type="application/xml")


@app.post("/api/payment/pay-wallet/{order_id}")
async def api_payment_pay_wallet(order_id: str, body: WalletPayRequest):
    """จ่ายด้วย wallet — deduct balance แล้วรัน BCSFE"""
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order")
    if order["status"] in ("paid", "done", "retrying"):
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")
    if is_order_expired(order):
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาสั่งใหม่")

    amount = int(order.get("amount", 0))
    balance = get_wallet_balance(body.username)
    if balance < amount:
        raise HTTPException(status_code=400, detail=f"ยอดเงินไม่พอ (มี ฿{balance} ต้องใช้ ฿{amount})")

    if not deduct_wallet(body.username, amount):
        raise HTTPException(status_code=400, detail="หักเงินไม่สำเร็จ กรุณาลองใหม่")

    update_order_status(order_id, "paid", {
        "paid_at":        datetime.now(_tz.utc).isoformat(),
        "payment_method": "wallet",
    })

    try:
        step_result = await run_bcsfe(_run_bcsfe_steps, order, order["transfer_code"], order["confirmation_code"])

        if not step_result["success"]:
            latest_tc = step_result.get("latest_tc")
            latest_cc = step_result.get("latest_cc")
            update_order_status(order_id, "bcsfe_failed", {
                "error": step_result["error"],
                "latest_transfer_code":     latest_tc,
                "latest_confirmation_code": latest_cc,
            })
            return {
                "success": False, "bcsfe_failed": True,
                "error": step_result["error"],
                "latest_transfer_code":     latest_tc,
                "latest_confirmation_code": latest_cc,
            }

        new_tc, new_cc = step_result["new_tc"], step_result["new_cc"]
        backup_save(new_tc or order["transfer_code"])
        update_order_status(order_id, "done", {
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "done_at":               datetime.now(_tz.utc).isoformat(),
        })
        return {
            "success":               True,
            "new_transfer_code":     new_tc,
            "new_confirmation_code": new_cc,
            "summary":               step_result["summary"],
        }

    except HTTPException:
        credit_wallet(body.username, amount)
        raise
    except Exception as e:
        # ให้ลูกค้ากรอกรหัสใหม่ (เหมือนกรอกรหัสผิดปกติ) ไม่คืนเงิน
        # เดิม: คืนเงินแต่สถานะค้างเป็น "paid" ตลอด (เช่น วางลิงก์ลงช่อง Transfer Code)
        # credit_wallet(body.username, amount)
        update_order_status(order_id, "bcsfe_failed", {"error": f"เกิดข้อผิดพลาด: {e}"})
        return {
            "success": False, "bcsfe_failed": True,
            "error": "Transfer Code หรือ Confirmation Code ไม่ถูกต้อง กรุณากรอกรหัสจากเกมใหม่อีกครั้ง",
            "latest_transfer_code": None, "latest_confirmation_code": None,
        }


@app.post("/api/code-shop/pay-wallet/{order_id}")
async def api_code_shop_pay_wallet(order_id: str, body: WalletPayRequest):
    """จ่าย code-shop ด้วย wallet"""
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order")
    if order.get("order_type") != "code_shop":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")
    if order["status"] == "done":
        raise HTTPException(status_code=400, detail="order นี้ดำเนินการแล้ว")
    if is_order_expired(order):
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาซื้อใหม่")

    amount = int(order.get("amount", 0))
    balance = get_wallet_balance(body.username)
    if balance < amount:
        raise HTTPException(status_code=400, detail=f"ยอดเงินไม่พอ (มี ฿{balance} ต้องใช้ ฿{amount})")

    stock_id = order.get("stock_id", "")
    stock = get_stock_by_order(order_id)
    if not stock:
        raise HTTPException(status_code=500, detail="ไม่พบรหัสที่จอง กรุณาติดต่อ admin")

    if not deduct_wallet(body.username, amount):
        raise HTTPException(status_code=400, detail="หักเงินไม่สำเร็จ กรุณาลองใหม่")

    mark_stock_sold(stock_id)
    update_order_status(order_id, "done", {
        "done_at":        datetime.now(_tz.utc).isoformat(),
        "payment_method": "wallet",
    })
    print(f"[CODE-SHOP] ✅ wallet order {order_id} ส่งรหัสให้ {body.username}")
    return {
        "success":           True,
        "transfer_code":     stock["transfer_code"],
        "confirmation_code": stock["confirmation_code"],
    }


# ══════════════════════════════════════════
# WALLET ENDPOINTS
# ══════════════════════════════════════════

@app.get("/api/wallet/balance")
def api_wallet_balance(username: str, session_token: str):
    if not verify_loyalty_session(username, session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    balance = get_wallet_balance(username)
    return {"balance": balance}


@app.post("/api/wallet/topup")
async def api_wallet_topup(body: WalletTopupRequest):
    """สร้าง order เติม wallet ผ่าน PromptPay"""
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    if body.amount < 1:
        raise HTTPException(status_code=400, detail="จำนวนเงินต้องมากกว่า 0 บาท")
    order = create_topup_order(body.username, body.amount, "promptpay")
    return {
        "success":  True,
        "order_id": order["order_id"],
        "amount":   order["amount"],
        "qr_base64": order["qr_base64"],
        "expires_at": order["expires_at"],
    }


@app.post("/api/wallet/verify/{order_id}")
async def api_wallet_verify(order_id: str, slip: UploadFile = File(...), session_token: str = Form(...), username: str = Form(...)):
    """verify สลิป PromptPay แล้วเติมเงิน wallet"""
    if not verify_loyalty_session(username, session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")

    order = get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="ไม่พบ order นี้")
    if order.get("order_type") != "topup":
        raise HTTPException(status_code=400, detail="order type ไม่ถูกต้อง")
    if order.get("username") != username:
        raise HTTPException(status_code=403, detail="ไม่มีสิทธิ์")
    if order["status"] == "done":
        raise HTTPException(status_code=400, detail="order นี้เติมเงินแล้ว")
    if is_order_expired(order):
        raise HTTPException(status_code=400, detail="order หมดอายุแล้ว กรุณาสร้างใหม่")

    slip_bytes = await slip.read()
    slip_result = await verify_slip(slip_bytes, order_id)
    if not slip_result["success"]:
        raise HTTPException(status_code=400, detail=slip_result["reason"])

    credited = int(order["amount"])
    mark_slip_used(slip_result.get("transaction_id", ""))
    update_order_status(order_id, "done", {"done_at": datetime.now(_tz.utc).isoformat()})
    surplus = slip_result.get("surplus", 0)
    total = credited + (surplus if surplus > 0 else 0)
    # เติมก้อนเดียว (เดิมเติม 2 รอบ เพิ่มโอกาสพังกลางทาง)
    if not credit_wallet(username, total):
        raise HTTPException(status_code=503, detail=(
            f"สลิปผ่านแล้ว แต่ระบบเติมเข้ากระเป๋าไม่สำเร็จชั่วคราว "
            f"— กรุณาแจ้งแอดมินพร้อมชื่อผู้ใช้ ร้านจะเติมให้ ฿{total} (ไม่ต้องส่งสลิปใหม่)"))
    credited = total
    # credit_wallet(username, credited)
    # if surplus > 0:
    #     credit_wallet(username, surplus)
    #     credited += surplus
    print(f"[WALLET] ✅ topup order {order_id} credited ฿{credited} to {username}")
    return {"success": True, "credited": credited, "balance": get_wallet_balance(username)}


@app.post("/api/wallet/topup-voucher")
async def api_wallet_topup_voucher(body: WalletVoucherRequest):
    """เติม wallet โดยตรงด้วยซองอั่งเป่า TrueMoney (ไม่ต้องมี order)"""
    if not verify_loyalty_session(body.username, body.session_token):
        raise HTTPException(status_code=401, detail="กรุณาเข้าสู่ระบบก่อน")
    result = await redeem_angpao_for_wallet(body.voucher_code, body.username)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["reason"])
    if not credit_wallet(body.username, result["credited"]):
        # ซองเปิดแล้ว เงินเข้าร้านแล้ว แต่เติมเข้ากระเป๋าไม่สำเร็จ (จดไว้ใน logs/pending_credits.jsonl แล้ว)
        # เดิมตอบ "สำเร็จ" ทั้งที่เงินไม่เข้า ลูกค้างงและส่งซองซ้ำไม่ได้
        raise HTTPException(status_code=503, detail=(
            f"รับซองแล้ว ฿{result['received']:.0f} แต่ระบบเติมเข้ากระเป๋าไม่สำเร็จชั่วคราว "
            f"— กรุณาแจ้งแอดมินพร้อมชื่อผู้ใช้ ร้านจะเติมให้ ฿{result['credited']} (ไม่ต้องส่งซองใหม่)"))
    balance = get_wallet_balance(body.username)
    return {
        "success":  True,
        "received": result["received"],
        "fee":      result["fee"],
        "credited": result["credited"],
        "balance":  balance,
    }


if __name__ == "__main__":
    import uvicorn
    print("๐€ BCSFE Order System เริ่มต้น...")
    print("๐“ เปิดหน้าเว็บ: http://localhost:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000)





