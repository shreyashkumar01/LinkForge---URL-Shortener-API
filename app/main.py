import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from . import security
from .cache import TTLCache
from .clicks import ClickBuffer
from .models import Base, Link, User, utcnow
from .schemas import Credentials, LinkCreate, LinkOut, LinkPage, Token

RESERVED = {"auth", "urls", "health", "docs", "redoc", "openapi.json"}
bearer = HTTPBearer(auto_error=False)


def create_app(database_url: str | None = None, secret_key: str | None = None,
               cache_size: int | None = None, cache_ttl: float | None = None) -> FastAPI:
    database_url = database_url or os.getenv("DATABASE_URL", "sqlite:///./linkforge.db")
    secret = secret_key or os.getenv("SECRET_KEY", "dev-only-change-me")
    cache_size = int(os.getenv("CACHE_SIZE", "10000")) if cache_size is None else cache_size
    cache_ttl = float(os.getenv("CACHE_TTL", "300")) if cache_ttl is None else cache_ttl

    kwargs = {"connect_args": {"check_same_thread": False}}
    if ":memory:" in database_url:
        kwargs["poolclass"] = StaticPool
    engine = create_engine(database_url, **kwargs)
    Base.metadata.create_all(engine)
    sm = sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        app.state.clicks.flush()  # don't lose buffered counts on shutdown

    app = FastAPI(title="LinkForge", lifespan=lifespan)
    app.state.engine, app.state.sessionmaker, app.state.secret = engine, sm, secret
    app.state.cache = TTLCache(cache_size, cache_ttl)
    app.state.clicks = ClickBuffer(sm)
    app.state.now = utcnow  # overridable clock (tests)

    def get_db(request: Request):
        with request.app.state.sessionmaker() as db:
            yield db

    def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                     db=Depends(get_db)) -> User:
        uid = security.decode_token(creds.credentials, secret) if creds else None
        user = db.get(User, uid) if uid else None
        if user is None:
            raise HTTPException(401, "Invalid or missing token")
        return user

    def to_out(link: Link, request: Request) -> LinkOut:
        return LinkOut(code=link.code, short_url=f"{str(request.base_url)}{link.code}",
                       target_url=link.target_url, created_at=link.created_at,
                       expires_at=link.expires_at, clicks=link.clicks)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/auth/register", status_code=201)
    def register(body: Credentials, db=Depends(get_db)):
        db.add(User(username=body.username, password_hash=security.hash_password(body.password)))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Username already taken")
        return {"username": body.username}

    @app.post("/auth/login", response_model=Token)
    def login(body: Credentials, db=Depends(get_db)):
        user = db.scalar(select(User).where(User.username == body.username))
        if not user or not security.verify_password(body.password, user.password_hash):
            raise HTTPException(401, "Incorrect username or password")
        return Token(access_token=security.create_token(user.id, secret))

    @app.post("/urls", status_code=201, response_model=LinkOut)
    def create_link(body: LinkCreate, request: Request, user: User = Depends(current_user),
                    db=Depends(get_db)):
        if body.alias and body.alias.lower() in RESERVED:
            raise HTTPException(422, "Alias is reserved")
        now = request.app.state.now()
        expires = None
        if body.expires_in_seconds:
            from datetime import timedelta
            expires = now + timedelta(seconds=body.expires_in_seconds)
        for _ in range(1 if body.alias else 5):  # retry random-code collisions
            link = Link(code=body.alias or security.generate_code(), target_url=str(body.url),
                        owner_id=user.id, created_at=now, expires_at=expires)
            db.add(link)
            try:
                db.commit()
                return to_out(link, request)
            except IntegrityError:
                db.rollback()
        raise HTTPException(409, "Alias already in use" if body.alias else "Could not allocate code")

    @app.get("/urls", response_model=LinkPage)
    def list_links(request: Request, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                   user: User = Depends(current_user), db=Depends(get_db)):
        request.app.state.clicks.flush()
        total = db.scalar(select(func.count()).select_from(Link).where(Link.owner_id == user.id))
        rows = db.scalars(select(Link).where(Link.owner_id == user.id)
                          .order_by(Link.created_at.desc(), Link.id.desc()).limit(limit).offset(offset)).all()
        return LinkPage(total=total, items=[to_out(r, request) for r in rows])

    @app.get("/urls/{code}", response_model=LinkOut)
    def link_stats(code: str, request: Request, user: User = Depends(current_user), db=Depends(get_db)):
        request.app.state.clicks.flush()
        link = db.scalar(select(Link).where(Link.code == code, Link.owner_id == user.id))
        if not link:
            raise HTTPException(404, "Link not found")
        return to_out(link, request)

    @app.delete("/urls/{code}", status_code=204)
    def delete_link(code: str, request: Request, user: User = Depends(current_user), db=Depends(get_db)):
        link = db.scalar(select(Link).where(Link.code == code, Link.owner_id == user.id))
        if not link:
            raise HTTPException(404, "Link not found")
        db.delete(link)
        db.commit()
        request.app.state.cache.invalidate(code)

    @app.get("/{code}")
    def redirect(code: str, request: Request):
        st = request.app.state
        entry = st.cache.get(code)
        if entry is None:
            with st.sessionmaker() as db:
                link = db.scalar(select(Link).where(Link.code == code))
                if not link:
                    raise HTTPException(404, "Short link not found")
                entry = (link.target_url, link.expires_at)
            st.cache.set(code, entry)
        target, expires = entry
        if expires and expires <= st.now():
            raise HTTPException(410, "Link has expired")
        st.clicks.hit(code)
        return RedirectResponse(target, status_code=307)

    return app
