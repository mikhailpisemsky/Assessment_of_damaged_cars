"""
DEMO: API оценки битых автомобилей.
FastAPI + SQLAlchemy + JWT (access/refresh) + RBAC (4 роли) + мок-AI/мок-парсер.
Без Celery, MinIO и внешних сайтов — только для демонстрации.
"""
import os
import json
import random
import hashlib
import asyncio
import statistics
import secrets
from datetime import datetime, timedelta, timezone
import hmac
import time
import uuid
import re
from typing import Optional, List, Dict, Any

import jwt as pyjwt
from fastapi import FastAPI, Depends, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy import (create_engine, Column, Integer, String, Float, Boolean,
                        DateTime, ForeignKey, JSON, Text)
from sqlalchemy.orm import sessionmaker, declarative_base, relationship, Session


DB_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg2://admin:secretpassword@localhost:5432/car_assessment",
)
# Скорость конвейера (1 = реальный темп; в тестах ставим 0.01)
PIPELINE_SPEED = float(os.environ.get("PIPELINE_SPEED", "1"))
# Демо-секрет: 64+ байта, чтобы не было warning про длину ключа.
# В продакшене задавать через переменную окружения SECRET_KEY.
SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    "demo_secret_key_change_me_0123456789abcdef_0123456789abcdef_0123456789",
)
ALGORITHM = "HS256"
ACCESS_TTL = timedelta(minutes=30)
REFRESH_TTL = timedelta(days=7)

engine = create_engine(DB_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
Base = declarative_base()


def utcnow():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- models
class Company(Base):
    __tablename__ = "companies"
    id = Column(Integer, primary_key=True)
    name = Column(String, default="Demo Company")
    retention_days = Column(Integer, default=7)
    default_region = Column(String, default="Екатеринбург")


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"))
    role = Column(String, nullable=False)          # head / mechanic / senior_mechanic / observer
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)


class RefreshTokenRow(Base):
    __tablename__ = "refresh_tokens"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    token_hash = Column(String, index=True, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    revoked = Column(Boolean, default=False, nullable=False)


class Vehicle(Base):
    __tablename__ = "vehicles"
    id = Column(Integer, primary_key=True)
    vin = Column(String, nullable=True)
    make = Column(String)
    model = Column(String)
    year = Column(Integer)
    source = Column(String, default="vin")          # vin / photo / manual


class Assessment(Base):
    __tablename__ = "assessments"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"))
    user_id = Column(Integer, ForeignKey("users.id"))
    vehicle_id = Column(Integer, ForeignKey("vehicles.id"))
    status = Column(String, default="queued")       # queued/processing/calculated/failed
    stage = Column(String, default="queued")        # queued/catalog/ai/parsing/calculated/failed
    region = Column(String, default="Екатеринбург")
    mileage = Column(Integer)
    damage_description = Column(Text)
    disassembly_cost = Column(Float, default=58500.0)
    recommended_total = Column(Float, default=0.0)
    created_at = Column(DateTime, default=utcnow)
    calculated_at = Column(DateTime, nullable=True)

    vehicle = relationship("Vehicle")
    items = relationship("AssessmentItem", cascade="all, delete-orphan")


class AssessmentItem(Base):
    __tablename__ = "assessment_items"
    id = Column(Integer, primary_key=True)
    assessment_id = Column(Integer, ForeignKey("assessments.id"), nullable=False)
    part_name = Column(String, nullable=False)
    catalog_price = Column(Float, default=0.0)
    median_price = Column(Float, nullable=True)
    offers_count = Column(Integer, default=0)
    data_quality_flag = Column(String, default="pending")   # ok/low_data_confidence/no_market_price
    # AI-слой (иммутабельный)
    ai_suitability = Column(String)                 # usable/conditionally/not_usable
    ai_confidence = Column(Float)
    ai_factors = Column(JSON)
    ai_key_tokens = Column(JSON)
    # Ручной слой (механик, приоритет над AI)
    manual_suitability = Column(String, nullable=True)
    manual_price = Column(Float, nullable=True)
    manual_included_in_total = Column(Boolean, nullable=True)

    offers = relationship("PriceOffer", cascade="all, delete-orphan")

    @property
    def effective_included(self):
        if self.manual_included_in_total is not None:
            return self.manual_included_in_total
        return self.data_quality_flag == "ok"

    @property
    def effective_price(self):
        if self.manual_price is not None:
            return self.manual_price
        return self.median_price


class PriceOffer(Base):
    __tablename__ = "price_offers"
    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("assessment_items.id"), nullable=False)
    source = Column(String)                          # avito / autoru
    price = Column(Float)
    url = Column(String)
    published_at = Column(String)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(Integer, primary_key=True)
    user_email = Column(String)
    action = Column(String)
    detail = Column(String)
    created_at = Column(DateTime, default=utcnow)


# ---------------------------------------------------------------- auth
def hash_password(password: str, salt: str = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return f"{salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return hmac_safe_eq(check.hex(), digest)


def hmac_safe_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def create_token(user: User, token_type: str) -> str:
    ttl = ACCESS_TTL if token_type == "access" else REFRESH_TTL
    payload = {
        "sub": str(user.id),
        "type": token_type,
        "email": user.email,
        "role": user.role,
        "exp": utcnow() + ttl,
        "iat": utcnow(),
    }
    return pyjwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str, expected_type: str) -> dict:
    try:
        payload = pyjwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Срок действия токена истёк")
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Неверный токен")
    if payload.get("type") != expected_type:
        raise HTTPException(status_code=401, detail="Неверный тип токена")
    return payload


bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    creds: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(lambda: None),
):
    # db подставится реальной зависимостью ниже; здесь проверяем только токен
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(
    creds: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if creds is None or not creds.credentials:
        raise HTTPException(status_code=401, detail="Не передан токен авторизации")
    payload = decode_token(creds.credentials, "access")
    user = db.get(User, int(payload["sub"]))
    if user is None:
        raise HTTPException(status_code=401, detail="Пользователь не найден")
    return user


def require_roles(*roles):
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403, detail="Недостаточно прав")
        return user
    return dependency


# ---------------------------------------------------------------- app
app = FastAPI(title="Assessment of Damaged Cars — DEMO API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class LoginIn(BaseModel):
    email: str
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


@app.post("/api/v1/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == data.email.strip().lower()).first()
    if user is None or not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    access = create_token(user, "access")
    refresh = create_token(user, "refresh")
    db.add(RefreshTokenRow(
        user_id=user.id,
        token_hash=hashlib.sha256(refresh.encode()).hexdigest(),
        expires_at=utcnow() + REFRESH_TTL,
    ))
    db.add(AuditLog(user_email=user.email, action="login"))
    db.commit()
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer"}


@app.post("/api/v1/auth/refresh")
def refresh(data: RefreshIn, db: Session = Depends(get_db)):
    row = db.query(RefreshTokenRow).filter(
        RefreshTokenRow.token_hash == hashlib.sha256(data.refresh_token.encode()).hexdigest()
    ).first()
    if row is None or row.revoked or row.expires_at < utcnow():
        raise HTTPException(status_code=401, detail="Refresh-токен недействителен")
    payload = decode_token(data.refresh_token, "refresh")
    user = db.get(User, int(payload["sub"]))
    if user is None:
        raise HTTPException(status_code=401, detail="Пользователь не найден")
    # Ротация: старый refresh отзываем, выдаём новую пару
    row.revoked = True
    access = create_token(user, "access")
    new_refresh = create_token(user, "refresh")
    db.add(RefreshTokenRow(
        user_id=user.id,
        token_hash=hashlib.sha256(new_refresh.encode()).hexdigest(),
        expires_at=utcnow() + REFRESH_TTL,
    ))
    db.commit()
    return {"access_token": access, "refresh_token": new_refresh, "token_type": "bearer"}


@app.get("/api/v1/auth/me")
def me(user: User = Depends(get_current_user)):
    return {"email": user.email, "role": user.role}


# ---------------------------------------------------------------- pipeline (mock)
PART_POOL = [
    ("Бампер передний", 18000),
    ("Крыло переднее левое", 15500),
    ("Дверь передняя левая", 32000),
    ("Фара левая", 12500),
    ("Капот", 21000),
    ("Решётка радиатора", 8400),
    ("Подвеска передняя (комплект)", 47000),
    ("Дверь задняя правая", 28500),
    ("Зеркало левое", 6500),
    ("АКПП", 95000),
]

PART_KEYWORDS = {
    "Бампер передний": ["бампер"],
    "Крыло переднее левое": ["крыло"],
    "Дверь передняя левая": ["двер"],
    "Фара левая": ["фара"],
    "Капот": ["капот"],
    "Решётка радиатора": ["решётк", "решетк", "радиатор"],
    "Подвеска передняя (комплект)": ["подвеск"],
    "Дверь задняя правая": ["двер"],
    "Зеркало левое": ["зеркал"],
    "АКПП": ["акпп", "коробк"],
}


def set_stage(db: Session, assessment_id: int, stage: str):
    a = db.get(Assessment, assessment_id)
    if a is None:
        return
    a.stage = stage
    a.status = "calculated" if stage == "calculated" else ("failed" if stage == "failed" else "processing")
    db.commit()


async def process_assessment(assessment_id: int):
    async def stage(name, seconds):
        await asyncio.sleep(max(0.01, seconds * PIPELINE_SPEED))
        with SessionLocal() as db:
            set_stage(db, assessment_id, name)

    # 1. Каталог
    await stage("catalog", 2.0)
    # 2. AI
    with SessionLocal() as db:
        generate_ai_items(db, assessment_id)
    await stage("ai", 3.0)
    # 3. Парсинг
    with SessionLocal() as db:
        generate_offers(db, assessment_id)
    await stage("parsing", 4.0)
    # 4. Расчёт
    with SessionLocal() as db:
        recalculate_total(db, assessment_id)
        a = db.get(Assessment, assessment_id)
        a.status = "calculated"
        a.stage = "calculated"
        a.calculated_at = utcnow()
        db.commit()


def text_matches(damage_description: str, part_name: str) -> bool:
    text = (damage_description or "").lower()
    return any(kw in text for kw in PART_KEYWORDS.get(part_name, []))


def generate_ai_items(db: Session, assessment_id: int):
    a = db.get(Assessment, assessment_id)
    if a is None:
        return
    rng = random.Random(a.id * 7919)   # детерминировано по id оценки
    mileage = a.mileage or 0
    k = rng.randint(5, 7)
    chosen = rng.sample(PART_POOL, k)
    for part_name, catalog in chosen:
        factors = []
        if part_name == "АКПП" and mileage > 100_000:
            suitability, confidence = "not_usable", 0.90
            factors.append({"name": "model_wear_rule", "value": "АКПП подлежит замене после 100 тыс. км",
                            "impact": "negative", "weight": 0.60, "source": "rule"})
            factors.append({"name": "mileage", "value": mileage, "impact": "negative",
                            "weight": 0.40, "source": "structured"})
            key_tokens = ["акпп", "пробег"]
        else:
            damaged = text_matches(a.damage_description, part_name)
            r = rng.random()
            if damaged:
                suitability, confidence = "not_usable", round(0.82 + r * 0.15, 2)
            elif r < 0.15:
                suitability, confidence = "conditionally", round(0.55 + r * 0.2, 2)
            else:
                suitability, confidence = "usable", round(0.70 + r * 0.25, 2)
            w_img, w_txt = (0.52, 0.28) if damaged else (0.40, 0.10)
            factors.append({"name": "image_damage_zone",
                            "value": "повреждения в зоне детали" if damaged else "повреждений не выявлено",
                            "impact": "negative" if damaged else "neutral", "weight": w_img, "source": "image"})
            factors.append({"name": "text_description_match",
                            "value": "совпадение с описанием повреждений" if damaged else "совпадений нет",
                            "impact": "negative" if damaged else "neutral", "weight": w_txt, "source": "text"})
            factors.append({"name": "mileage", "value": mileage, "impact": "neutral",
                            "weight": 0.08, "source": "structured"})
            factors.append({"name": "model_wear_rule", "value": "правило износа не сработало",
                            "impact": "neutral", "weight": 0.10, "source": "rule"})
            key_tokens = [w for w in ("удар", "деформация", "замена", "треснул", "мят")
                          if w in (a.damage_description or "").lower()]
        db.add(AssessmentItem(
            assessment_id=assessment_id,
            part_name=part_name,
            catalog_price=catalog,
            ai_suitability=suitability,
            ai_confidence=confidence,
            ai_factors=factors,
            ai_key_tokens=key_tokens or ["-"],
        ))
    db.commit()


def generate_offers(db: Session, assessment_id: int):
    a = db.get(Assessment, assessment_id)
    if a is None:
        return
    rng = random.Random(a.id * 104729)
    for item in db.query(AssessmentItem).filter(AssessmentItem.assessment_id == assessment_id).all():
        if item.ai_suitability == "not_usable":
            item.offers_count = 0
            item.data_quality_flag = "no_market_price"
            item.reference_price = round(item.catalog_price * 0.20)
            item.reference_basis = f"каталожная цена {item.catalog_price:,.0f} × КЛН 0.20".replace(",", " ")
            continue
        n = rng.choice([0, 0, 1, 2, 3, 3, 4, 5, 6])
        item.offers_count = n
        if n == 0:
            item.data_quality_flag = "no_market_price"
            item.reference_price = round(item.catalog_price * 0.20)
            item.reference_basis = f"каталожная цена {item.catalog_price:,.0f} × КЛН 0.20".replace(",", " ")
            continue
        prices = []
        for i in range(n):
            price = round(item.catalog_price * (0.70 + rng.random() * 0.60) / 100) * 100
            prices.append(price)
            db.add(PriceOffer(
                item_id=item.id,
                source=rng.choice(["avito", "autoru"]),
                price=price,
                url=f"https://demo.example.com/offer/{assessment_id}/{item.id}/{i}",
                published_at=(utcnow() - timedelta(days=rng.randint(0, 20))).date().isoformat(),
            ))
        item.median_price = statistics.median(prices)
        item.data_quality_flag = "ok" if n >= 3 else "low_data_confidence"
        item.reference_basis = f"мало данных: {n} объявл." if n < 3 else None
    db.commit()


def recalculate_total(db: Session, assessment_id: int):
    a = db.get(Assessment, assessment_id)
    if a is None:
        return
    total = 0.0
    for item in db.query(AssessmentItem).filter(AssessmentItem.assessment_id == assessment_id).all():
        if item.effective_included and item.effective_price:
            total += item.effective_price
    a.recommended_total = max(0.0, total - (a.disassembly_cost or 0))
    db.commit()


# ---------------------------------------------------------------- schemas
class AssessmentIn(BaseModel):
    vin: str = ""
    make: str = ""
    model: str = ""
    year: int | None = None
    mileage: int | None = None
    region: str = "Екатеринбург"
    damage_description: str = ""


class ItemUpdate(BaseModel):
    item_id: int
    manual_included_in_total: bool | None = None
    manual_price: float | None = None


def item_to_dict(item: AssessmentItem) -> dict:
    return {
        "id": item.id,
        "part": item.part_name,
        "suitability": item.manual_suitability or item.ai_suitability,
        "ai_suitability": item.ai_suitability,
        "confidence": item.ai_confidence,
        "factors": item.ai_factors or [],
        "key_tokens": item.ai_key_tokens or [],
        "median_price": item.median_price,
        "offers_count": item.offers_count,
        "data_quality_flag": item.data_quality_flag,
        "reference_price": item.reference_price if hasattr(item, "reference_price") else None,
        "reference_basis": item.reference_basis,
        "manual_price": item.manual_price,
        "manual_included_in_total": item.manual_included_in_total,
        "included_in_total": item.effective_included,
        "offers": [
            {"source": o.source, "price": o.price, "url": o.url, "published_at": o.published_at}
            for o in item.offers
        ],
    }


def assessment_payload(db: Session, a: Assessment) -> dict:
    items = db.query(AssessmentItem).filter(AssessmentItem.assessment_id == a.id).all()
    sum_included = sum(i.effective_price for i in items if i.effective_included and i.effective_price)
    excluded = [i for i in items if not i.effective_included]
    manual_edits = any(i.manual_price is not None or i.manual_included_in_total is not None for i in items)
    summary = (f"Итог = {sum_included:,.0f} − {a.disassembly_cost:,.0f}. "
               f"Исключено {len(excluded)} деталей.").replace(",", " ")
    if manual_edits:
        summary += " Данные скорректированы вручную."
    return {
        "schema_version": "1.1",
        "id": a.id,
        "status": a.status,
        "stage": a.stage,
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "vehicle": {
            "vin": a.vehicle.vin,
            "make": a.vehicle.make,
            "model": a.vehicle.model,
            "year": a.vehicle.year,
            "source": a.vehicle.source,
        },
        "mileage": a.mileage,
        "region": a.region,
        "damage_description": a.damage_description,
        "disassembly_cost": a.disassembly_cost,
        "items": [item_to_dict(i) for i in items],
        "calculation": {
            "sum_median_included": round(sum_included),
            "disassembly_cost": a.disassembly_cost,
            "recommended_total": round(a.recommended_total),
        },
        "explanation": {
            "summary": summary,
            "summary_template": True,
        },
    }


# ---------------------------------------------------------------- endpoints
@app.post("/api/v1/assessments", status_code=201)
def create_assessment(
    data: AssessmentIn,
    user: User = Depends(require_roles("mechanic", "senior_mechanic")),
    db: Session = Depends(get_db),
):
    if data.vin.strip():
        vehicle = Vehicle(vin=data.vin.strip(), make=data.make, model=data.model,
                          year=data.year, source="vin")
    else:
        vehicle = Vehicle(make=data.make or "Не определено", model=data.model or "по фото",
                          year=data.year, source="photo")
    db.add(vehicle)
    db.flush()
    a = Assessment(
        company_id=user.company_id,
        user_id=user.id,
        vehicle_id=vehicle.id,
        region=data.region or "Екатеринбург",
        mileage=data.mileage,
        damage_description=data.damage_description,
        disassembly_cost=58500.0,
    )
    db.add(a)
    db.commit()
    db.add(AuditLog(user_email=user.email, action="create_assessment", detail=f"assessment {a.id}"))
    db.commit()
    asyncio.get_event_loop().create_task(process_assessment(a.id))
    return {"id": a.id, "status": a.status, "stage": a.stage}


@app.get("/api/v1/assessments")
def list_assessments(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(Assessment).order_by(Assessment.id.desc()).all()
    result = []
    for a in rows:
        result.append({
            "id": a.id,
            "make": a.vehicle.make if a.vehicle else None,
            "model": a.vehicle.model if a.vehicle else None,
            "year": a.vehicle.year if a.vehicle else None,
            "status": a.status,
            "stage": a.stage,
            "recommended_total": round(a.recommended_total) if a.recommended_total else None,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        })
    return result


@app.get("/api/v1/assessments/{aid}/status")
def assessment_status(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(Assessment, aid)
    if a is None:
        raise HTTPException(status_code=404, detail="Оценка не найдена")
    return {"status": a.status, "stage": a.stage}


@app.get("/api/v1/assessments/{aid}")
def get_assessment(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(Assessment, aid)
    if a is None:
        raise HTTPException(status_code=404, detail="Оценка не найдена")
    return assessment_payload(db, a)


@app.patch("/api/v1/assessments/{aid}/items")
def patch_items(
    aid: int,
    updates: list[ItemUpdate] = Body(...),
    user: User = Depends(require_roles("mechanic", "senior_mechanic")),
    db: Session = Depends(get_db),
):
    a = db.get(Assessment, aid)
    if a is None:
        raise HTTPException(status_code=404, detail="Оценка не найдена")
    for u in updates:
        item = db.get(AssessmentItem, u.item_id)
        if item is None or item.assessment_id != aid:
            continue
        if u.manual_included_in_total is not None:
            item.manual_included_in_total = u.manual_included_in_total
            db.add(AuditLog(user_email=user.email, action="manual_included",
                            detail=f"item {item.id} -> {u.manual_included_in_total}"))
        if u.manual_price is not None:
            item.manual_price = u.manual_price
            db.add(AuditLog(user_email=user.email, action="manual_price",
                            detail=f"item {item.id} -> {u.manual_price}"))
    db.commit()
    recalculate_total(db, aid)
    db.refresh(a)
    return {"recommended_total": round(a.recommended_total)}


@app.get("/api/v1/assessments/{aid}/export")
def export_assessment(aid: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    a = db.get(Assessment, aid)
    if a is None:
        raise HTTPException(status_code=404, detail="Оценка не найдена")
    return assessment_payload(db, a)


# ---------------------------------------------------------------- seeding
DEMO_USERS = [
    ("head@demo.ru", "head", "Руководитель"),
    ("mech@demo.ru", "mechanic", "Механик"),
    ("senior@demo.ru", "senior_mechanic", "Старший механик"),
    ("observer@demo.ru", "observer", "Наблюдатель"),
]
DEMO_PASSWORD = "demo1234"


def seed():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        if db.query(User).count() == 0:
            company = Company(name="Demo Company")
            db.add(company)
            db.flush()
            for email, role, _ in DEMO_USERS:
                db.add(User(company_id=company.id, role=role, email=email,
                            password_hash=hash_password(DEMO_PASSWORD)))
            db.commit()


seed()
