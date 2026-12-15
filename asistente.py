#!/usr/bin/env python3
"""
MT90 Tracción — Agente IA
Asistente de captación para agentes Remax
"""

import os, json, glob, uuid, re, time, datetime, base64, colorsys
from functools import wraps
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, request, Response, render_template, session, redirect, url_for
from werkzeug.security import generate_password_hash, check_password_hash
import anthropic
import requests as _req
import config_ia as cfg
import acm_scraper
import reel_generator

SUPABASE_URL   = os.environ.get("SUPABASE_URL", "").strip()
SUPABASE_KEY   = os.environ.get("SUPABASE_KEY", "").strip()
RADAR_TOKEN    = os.environ.get("RADAR_TOKEN", "mt90_radar_2024").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()

def _supa_hdrs():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }

_agentes_cache    = {}
_agentes_cache_ts = 0
_AGENTES_CACHE_TTL = 15  # segundos


def obtener_agentes(forzar=False):
    """Devuelve {key: {nombre,email,password_hash,oficina,barrios,activo}} desde Supabase (con cache corta)."""
    global _agentes_cache, _agentes_cache_ts
    if not forzar and _agentes_cache and (time.time() - _agentes_cache_ts) < _AGENTES_CACHE_TTL:
        return _agentes_cache
    try:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/agentes",
            headers=_supa_hdrs(),
            params={"select": "*"},
            timeout=10,
        )
        if r.ok:
            _agentes_cache = {row["key"]: row for row in r.json()}
            _agentes_cache_ts = time.time()
    except Exception as e:
        print(f"[obtener_agentes] {e}")
    return _agentes_cache or cfg.AGENTES


app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "mt90_traccion_secret_2024")
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.errorhandler(Exception)
def _error_handler_global(e):
    # Red de seguridad: sin esto, cualquier excepción no prevista en una ruta
    # (algo que se nos escapó envolver en try/except) le mostraba al agente
    # la página cruda de Flask ("Internal Server Error", sin pistas) en vez
    # de un mensaje entendible. No reemplaza arreglar la causa real, pero
    # evita que una falla puntual se vea como que "se rompió todo el CRM".
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e
    print(f"[ERROR no capturado] {request.method} {request.path}: {e}")
    if request.path.startswith(("/contactos", "/campanas", "/eventos", "/teamquest", "/selecciones", "/seleccion", "/reel", "/acm", "/chat")):
        return {"error": "Algo falló de nuestro lado. Probá de nuevo en un momento."}, 500
    return "Ocurrió un error. Probá de nuevo en un momento.", 500

client = anthropic.Anthropic(api_key=cfg.ANTHROPIC_API_KEY, max_retries=3)

# Historial en memoria (app local, un solo usuario)
_historiales = {}   # session_id -> list of messages
_agentes     = {}   # session_id -> agente_key
_ultimo_acm  = {}   # session_id -> {barrio, tipo, m2, ambientes, contenido, agente_nombre}
_radar_cache = {}   # agente_key -> {contenido, nombre}


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("loggeado"):
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def _password_ok(ag, password):
    """Soporta hash (werkzeug) para cuentas nuevas y password en texto plano para las 3 cuentas históricas."""
    hashed = ag.get("password_hash")
    if hashed:
        return check_password_hash(hashed, password)
    return ag.get("password") == password


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email    = (request.form.get("email")    or "").strip().lower()
        password = (request.form.get("password") or "").strip()
        agentes = obtener_agentes(forzar=True)
        for key, ag in agentes.items():
            if ag["email"].lower() == email and _password_ok(ag, password):
                if not ag.get("activo", True):
                    return render_template("login.html", error="Tu cuenta está pendiente de aprobación. Contactá al administrador.")
                session["loggeado"]   = True
                session["agente_key"] = key
                sid = get_sid()
                _agentes[sid] = key
                return redirect(url_for("crm"))
        return render_template("login.html", error="Email o contraseña incorrectos.")
    if session.get("loggeado"):
        return redirect(url_for("index"))
    return render_template("login.html", error=None)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        nombre      = (request.form.get("nombre")   or "").strip()
        email       = (request.form.get("email")    or "").strip().lower()
        password    = (request.form.get("password") or "").strip()
        oficina     = (request.form.get("oficina")  or "").strip()
        barrios_raw = (request.form.get("barrios")  or "").strip()
        barrios     = [b.strip().lower() for b in barrios_raw.split(",") if b.strip()]

        if not (nombre and email and password and oficina):
            return render_template("register.html", error="Completá todos los campos.")
        if len(password) < 6:
            return render_template("register.html", error="La contraseña debe tener al menos 6 caracteres.")

        agentes = obtener_agentes(forzar=True)
        if any(ag["email"].lower() == email for ag in agentes.values()):
            return render_template("register.html", error="Ya existe una cuenta con ese email.")

        key = re.sub(r"[^a-z0-9]+", "-", nombre.lower()).strip("-") or "agente"
        if key in agentes:
            key = f"{key}-{str(uuid.uuid4())[:4]}"

        row = {
            "key":           key,
            "nombre":        nombre,
            "email":         email,
            "password_hash": generate_password_hash(password),
            "oficina":       oficina,
            "barrios":       barrios,
            "activo":        False,
        }
        try:
            r = _req.post(
                f"{SUPABASE_URL}/rest/v1/agentes",
                headers={**_supa_hdrs(), "Prefer": "return=minimal"},
                json=row,
                timeout=10,
            )
            if not r.ok:
                print(f"[REGISTER supabase] {r.status_code} {r.text}")
                return render_template("register.html", error="No se pudo crear la cuenta. Probá de nuevo.")
        except Exception as e:
            print(f"[REGISTER] {e}")
            return render_template("register.html", error="No se pudo crear la cuenta. Probá de nuevo.")

        obtener_agentes(forzar=True)
        return render_template("register.html", ok=True)
    return render_template("register.html", error=None)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return decorated


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        password = (request.form.get("password") or "").strip()
        if ADMIN_PASSWORD and password == ADMIN_PASSWORD:
            session.clear()
            session["is_admin"] = True
            return redirect(url_for("admin_panel"))
        return render_template("admin_login.html", error="Contraseña incorrecta.")
    if session.get("is_admin"):
        return redirect(url_for("admin_panel"))
    return render_template("admin_login.html", error=None)


@app.route("/admin/logout")
def admin_logout():
    session.pop("is_admin", None)
    return redirect(url_for("admin_login"))


@app.route("/admin")
@admin_required
def admin_panel():
    agentes = obtener_agentes(forzar=True)
    pendientes = {k: v for k, v in agentes.items() if not v.get("activo", True)}
    activos    = {k: v for k, v in agentes.items() if v.get("activo", True)}
    return render_template("admin.html", pendientes=pendientes, activos=activos)


def _admin_patch_agente(key, cambios):
    _req.patch(
        f"{SUPABASE_URL}/rest/v1/agentes",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"key": f"eq.{key}"},
        json=cambios,
        timeout=10,
    )
    obtener_agentes(forzar=True)


@app.route("/admin/agentes/<key>/aprobar", methods=["POST"])
@admin_required
def admin_aprobar(key):
    _admin_patch_agente(key, {"activo": True})
    return redirect(url_for("admin_panel"))


@app.route("/admin/agentes/<key>/desactivar", methods=["POST"])
@admin_required
def admin_desactivar(key):
    _admin_patch_agente(key, {"activo": False})
    return redirect(url_for("admin_panel"))


@app.route("/admin/agentes/<key>/eliminar", methods=["POST"])
@admin_required
def admin_eliminar(key):
    try:
        _req.delete(
            f"{SUPABASE_URL}/rest/v1/agentes",
            headers=_supa_hdrs(),
            params={"key": f"eq.{key}"},
            timeout=10,
        )
    except Exception as e:
        print(f"[admin_eliminar] {e}")
    obtener_agentes(forzar=True)
    return redirect(url_for("admin_panel"))


def get_sid():
    if "sid" not in session:
        session["sid"] = str(uuid.uuid4())
    return session["sid"]


_RADAR_DIR = os.path.join(os.path.dirname(__file__), "_radar_disk")
os.makedirs(_RADAR_DIR, exist_ok=True)


def _radar_disk_path(agente_key: str) -> str:
    return os.path.join(_RADAR_DIR, f"{agente_key}.json")


def cargar_radar_hoy(agente_key: str = "") -> str:
    hoy = datetime.date.today().isoformat()
    # 1. Memoria (más rápido)
    if agente_key and agente_key in _radar_cache:
        cache = _radar_cache[agente_key]
        if cache.get("fecha") == hoy:
            return f"\n\n[RADAR DE HOY — {cache['nombre']}]\n{cache['contenido'][:3000]}"
    # 2. Disco (sobrevive sleep de Render)
    if agente_key:
        path = _radar_disk_path(agente_key)
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("fecha") == hoy:
                    _radar_cache[agente_key] = data
                    return f"\n\n[RADAR DE HOY — {data['nombre']}]\n{data['contenido'][:3000]}"
            except Exception:
                pass
    # 3. Fallback: archivos locales (solo cuando corre en la misma máquina)
    radar_dir = os.path.join(os.path.dirname(__file__), "..", "radar_captacion")
    archivos = []
    for patron in ["radar_facebook_email.html", "radar_email.html", "radar_*.html"]:
        archivos.extend(glob.glob(os.path.join(radar_dir, patron)))
    if not archivos:
        return ""
    archivos.sort(key=os.path.getmtime, reverse=True)
    try:
        with open(archivos[0], encoding="utf-8") as f:
            contenido = f.read()
        texto = re.sub(r'<style[^>]*>.*?</style>', '', contenido, flags=re.DOTALL)
        texto = re.sub(r'<[^>]+>', ' ', texto)
        texto = re.sub(r'\s+', ' ', texto).strip()
        nombre = os.path.basename(archivos[0])
        return f"\n\n[RADAR DE HOY — {nombre}]\n{texto[:3000]}"
    except Exception:
        return ""


@app.route("/upload_radar", methods=["POST"])
def upload_radar():
    data    = request.get_json()
    token   = data.get("token", "")
    if token != RADAR_TOKEN:
        return {"error": "No autorizado"}, 401
    agente   = data.get("agente", "")
    html     = data.get("html", "")
    nombre   = data.get("nombre", "radar.html")
    if not agente or not html:
        return {"error": "Faltan datos"}, 400
    texto = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.DOTALL)
    texto = re.sub(r'<[^>]+>', ' ', texto)
    texto = re.sub(r'\s+', ' ', texto).strip()
    hoy = datetime.date.today().isoformat()
    entry = {"contenido": texto, "nombre": nombre, "fecha": hoy}
    _radar_cache[agente] = entry
    # Persistir en disco para sobrevivir sleep de Render
    try:
        with open(_radar_disk_path(agente), "w", encoding="utf-8") as f:
            json.dump(entry, f, ensure_ascii=False)
    except Exception as e:
        print(f"[RADAR] No se pudo guardar en disco: {e}")
    return {"ok": True, "agente": agente, "fecha": hoy, "chars": len(texto)}


@app.route("/radar/stats", methods=["POST"])
def subir_radar_stats():
    """El Radar sube acá, además del mail de siempre, estadísticas agregadas
    por zona+tipo (competencia, velocidad de venta) — es la base de datos
    real detrás del dashboard de difusión/pauta (ver /difusion/*). No
    reemplaza el mail, es una vía paralela estructurada para poder
    consultarlas después sin tener que volver a scrapear nada."""
    data = request.get_json(silent=True) or {}
    if data.get("token") != RADAR_TOKEN:
        return {"error": "No autorizado"}, 401
    agente = data.get("agente", "")
    filas = data.get("stats") or []
    if not agente or not filas:
        return {"error": "Faltan datos"}, 400
    for f in filas:
        f["agente"] = agente
    try:
        r = _req.post(
            f"{SUPABASE_URL}/rest/v1/radar_zona_stats",
            headers={**_supa_hdrs(), "Prefer": "resolution=merge-duplicates,return=minimal"},
            params={"on_conflict": "agente,barrio,tipo_inmueble,fecha"},
            json=filas,
            timeout=15,
        )
        if not r.ok:
            print(f"[radar_zona_stats] {r.status_code}: {r.text}")
            return {"error": r.text}, 500
    except Exception as e:
        print(f"[radar_zona_stats] {e}")
        return {"error": str(e)}, 500
    return {"ok": True, "filas": len(filas)}


def _ultima_fila_por_zona(filas):
    """De una lista de radar_zona_stats ordenada por fecha desc, se queda
    con la más reciente por (barrio, tipo_inmueble)."""
    vistos = set()
    zonas = []
    for f in filas:
        clave = (f["barrio"], f["tipo_inmueble"])
        if clave in vistos:
            continue
        vistos.add(clave)
        zonas.append(f)
    return zonas


@app.route("/difusion/zonas", methods=["GET"])
@login_required
def difusion_zonas():
    """Dashboard de competencia/velocidad por zona — datos reales del Radar
    de este agente, no estimaciones. Base para decidir dónde conviene
    invertir en difusión y dónde no hace falta."""
    agente_key = session.get("agente_key", "")
    try:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/radar_zona_stats",
            headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "select": "*", "order": "fecha.desc"},
            timeout=15,
        )
        if not r.ok:
            return {"error": r.text}, 500
        filas = r.json()
    except Exception as e:
        return {"error": str(e)}, 500

    zonas = _ultima_fila_por_zona(filas)
    zonas.sort(key=lambda z: z.get("cantidad_activas") or 0, reverse=True)
    return {"zonas": zonas, "actualizado": zonas[0]["fecha"] if zonas else None}


def _nivel_competencia(cantidad):
    # Calibrado contra el total REAL que da Zonaprop por zona (no lo que
    # alcanzamos a scrapear) — ej. Villa Urquiza departamentos ≈2900,
    # Núñez casas ≈100. Son umbrales iniciales con pocos datos reales
    # todavía; conviene revisarlos cuando haya más zonas/agentes para
    # comparar.
    if cantidad >= 1000:
        return "alta"
    if cantidad >= 300:
        return "media"
    return "baja"


def _nivel_velocidad(dias):
    if dias is None:
        return "sin_datos"
    if dias <= 45:
        return "rapida"
    if dias <= 90:
        return "media"
    return "lenta"


@app.route("/difusion/calculadora", methods=["POST"])
@login_required
def difusion_calculadora():
    """Reparte un presupuesto de difusión según la competencia REAL de la
    zona donde más oportunidades tiene el agente — no inventa costos de
    Meta/Google Ads (eso varía día a día), da una proporción razonada."""
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    moneda = data.get("moneda") if data.get("moneda") in ("ARS", "USD") else "ARS"
    barrio_elegido = (data.get("barrio") or "").strip()
    tipo_elegido = (data.get("tipo_inmueble") or "").strip()
    try:
        presupuesto = float(data.get("presupuesto") or 0)
    except (TypeError, ValueError):
        return {"error": "Presupuesto inválido"}, 400
    if presupuesto <= 0:
        return {"error": "Ingresá un presupuesto mayor a 0"}, 400

    try:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/radar_zona_stats",
            headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "select": "*", "order": "fecha.desc"},
            timeout=15,
        )
        filas = r.json() if r.ok else []
    except Exception:
        filas = []

    zonas = _ultima_fila_por_zona(filas)
    if not zonas:
        return {"error": "Todavía no hay datos de competencia de tus zonas — corré el Radar al menos una vez."}, 400

    # El agente elige a qué zona suya aplicar el presupuesto — antes se
    # elegía sola "la de más actividad", lo que confundía (siempre daba la
    # misma zona sin que quede claro por qué, y no dejaba calcular para la
    # zona donde el agente realmente tiene una propiedad para promocionar).
    zona_top = None
    if barrio_elegido and tipo_elegido:
        for z in zonas:
            if z.get("barrio") == barrio_elegido and z.get("tipo_inmueble") == tipo_elegido:
                zona_top = z
                break
    if zona_top is None:
        zona_top = max(zonas, key=lambda z: z.get("cantidad_activas") or 0)
    competencia = _nivel_competencia(zona_top.get("cantidad_activas") or 0)
    velocidad = _nivel_velocidad(zona_top.get("dias_promedio_publicado"))
    barrio_tit = zona_top["barrio"].replace("-", " ").title()

    if competencia == "alta":
        pct_portal, pct_redes = 0.65, 0.35
        motivo_portal = f"{barrio_tit} tiene {zona_top['cantidad_activas']} propiedades activas compitiendo — con tanta oferta, probá primero destacar para no quedar tapado."
    elif competencia == "media":
        pct_portal, pct_redes = 0.5, 0.5
        motivo_portal = f"Competencia media en {barrio_tit} ({zona_top['cantidad_activas']} activas) — vale la pena repartir entre destacar y redes."
    else:
        pct_portal, pct_redes = 0.35, 0.65
        motivo_portal = f"Poca competencia en {barrio_tit} ({zona_top['cantidad_activas']} activas) — no hace falta pelear visibilidad en el portal, conviene invertir más en redes para generar demanda nueva."

    # Evidencia propia (ver /difusion/destaques): si ya hay suficientes
    # respuestas de este agente sobre si destacar le sirvió, se la mostramos
    # tal cual en vez de dejar el motivo de arriba como si fuera un hecho
    # comprobado — es una sugerencia según la competencia, la evidencia real
    # (si la hay) manda.
    evidencia_destacado = None
    try:
        rd = _req.get(
            f"{SUPABASE_URL}/rest/v1/destaques_feedback",
            headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "funciono": "not.is.null", "select": "funciono"},
            timeout=10,
        )
        respondidos = rd.json() if rd.ok else []
    except Exception:
        respondidos = []
    if len(respondidos) >= 3:
        funciono_si = sum(1 for f in respondidos if f.get("funciono") is True)
        pct_si = round(100 * funciono_si / len(respondidos))
        evidencia_destacado = f"De tus últimos {len(respondidos)} destacados que respondiste, {funciono_si} te generaron más consultas ({pct_si}%) — guiate más por esto que por la competencia de la zona."

    nota_velocidad = None
    if velocidad == "lenta":
        dias = zona_top.get("dias_promedio_publicado") or 0
        nota_velocidad = f"Las propiedades en {barrio_tit} tardan en promedio {dias:.0f} días en venderse — antes de sumar más presupuesto a difusión, vale la pena revisar si el precio está en línea con el mercado (ver ACM)."

    return {
        "presupuesto": presupuesto,
        "moneda": moneda,
        "zona_referencia": {
            "barrio": barrio_tit, "tipo_inmueble": zona_top["tipo_inmueble"],
            "cantidad_activas": zona_top["cantidad_activas"],
            "dias_promedio_publicado": zona_top.get("dias_promedio_publicado"),
        },
        "evidencia_destacado": evidencia_destacado,
        "reparto": [
            {
                "canal": "Destacar en el portal", "pct": round(pct_portal * 100), "monto": round(presupuesto * pct_portal), "motivo": motivo_portal,
                "pasos": [
                    "Entrá a Zonaprop (o MercadoLibre) con tu cuenta de anunciante.",
                    "Elegí la publicación de esta propiedad → botón \"Destacar\" / \"Mejorar visibilidad\".",
                    "Confirmá el paquete que te ofrezca el portal en el momento — el costo exacto lo fija el portal, no es algo que podamos calcular nosotros.",
                ],
            },
            {
                "canal": "Redes sociales (posteo boosteado)", "pct": round(pct_redes * 100), "monto": round(presupuesto * pct_redes),
                "motivo": "Para llegar a compradores que todavía no están mirando el portal, y a dueños que publican por su cuenta.",
                "pasos": [
                    "Desde Instagram o Facebook, abrí el posteo de la propiedad (o generá uno con fotos reales).",
                    "Tocá \"Promocionar publicación\" → objetivo \"Más mensajes\" o \"Más visitas al perfil\".",
                    f"Radio de alcance: 5-8 km alrededor de {barrio_tit} — ahí es donde vive tu comprador más probable.",
                    "Cargá el monto de esta franja como presupuesto de la campaña y confirmá la duración (el costo por clic/alcance lo fija la plataforma en el momento).",
                ],
            },
        ],
        "nota_velocidad": nota_velocidad,
        "aviso": "Esto es una guía según la competencia real de tus zonas, no un costo exacto de Meta/Google Ads — esos precios varían día a día, conviene chequearlos al momento de pautar.",
        "zonas_disponibles": len(zonas),
    }


# ── Tracking real de "¿destacar sirvió?" ────────────────────────────────
# Varios agentes dijeron (sin un argumento concreto) que destacar en el
# portal "no siempre se justifica". En vez de ajustar el reparto de la
# calculadora a ciegas por un comentario suelto, se junta evidencia propia
# de MT90: el agente marca cuándo destacó algo, a los pocos días el CRM le
# pregunta si le sirvió, y esa respuesta queda guardada. Con eso, en unas
# semanas hay data real (no una sensación) para saber si vale la pena.
DIAS_ESPERA_FEEDBACK_DESTAQUE = 5


@app.route("/difusion/destaque", methods=["POST"])
@login_required
def difusion_registrar_destaque():
    """El agente marca que acaba de destacar una propiedad en el portal,
    para una zona/tipo puntual. Sin respuesta todavía (se pide a los
    pocos días, ver /difusion/destaques)."""
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    barrio = (data.get("barrio") or "").strip()
    tipo_inmueble = (data.get("tipo_inmueble") or "").strip()
    if not barrio or not tipo_inmueble:
        return {"error": "Falta barrio o tipo_inmueble"}, 400
    try:
        r = _req.post(
            f"{SUPABASE_URL}/rest/v1/destaques_feedback",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            json={"agente": agente_key, "barrio": barrio, "tipo_inmueble": tipo_inmueble},
            timeout=10,
        )
        if not r.ok:
            return {"error": r.text}, 500
    except Exception as e:
        return {"error": str(e)}, 500
    return {"ok": True}


@app.route("/difusion/destaques", methods=["GET"])
@login_required
def difusion_destaques():
    """Pendientes de responder (destacados de hace >= N días sin feedback
    todavía) + estadística propia del agente para mostrar en la calculadora."""
    agente_key = session.get("agente_key", "")
    try:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/destaques_feedback",
            headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "select": "*", "order": "created_at.desc", "limit": "200"},
            timeout=15,
        )
        filas = r.json() if r.ok else []
    except Exception:
        filas = []

    corte = (datetime.datetime.now() - datetime.timedelta(days=DIAS_ESPERA_FEEDBACK_DESTAQUE)).isoformat()
    pendientes = [
        f for f in filas
        if f.get("funciono") is None and f.get("created_at") and f["created_at"] <= corte
    ]
    respondidos = [f for f in filas if f.get("funciono") is not None]
    funciono_si = sum(1 for f in respondidos if f.get("funciono") is True)

    return {
        "pendientes": pendientes[:5],
        "stats": {"total_respondidos": len(respondidos), "funciono_si": funciono_si},
    }


@app.route("/difusion/destaque/<int:destaque_id>/feedback", methods=["POST"])
@login_required
def difusion_destaque_feedback(destaque_id):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    funciono = data.get("funciono")
    if not isinstance(funciono, bool):
        return {"error": "Falta funciono (true/false)"}, 400
    try:
        r = _req.patch(
            f"{SUPABASE_URL}/rest/v1/destaques_feedback",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            params={"id": f"eq.{destaque_id}", "agente": f"eq.{agente_key}"},
            json={"funciono": funciono, "fecha_respuesta": datetime.datetime.now().isoformat()},
            timeout=10,
        )
        if not r.ok:
            return {"error": r.text}, 500
    except Exception as e:
        return {"error": str(e)}, 500
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════
#  DUEÑO VENDE — captación de propietarios que publican por su cuenta
# ══════════════════════════════════════════════════════════════════════
# Objetivo: NO mandar más mensajes. Que cada contacto sea pocos, oportunos,
# relevantes y bien escritos. Ver los principios completos en la spec — acá
# solo el resumen que guía el código: relevancia antes que servicio, un
# detalle concreto de la propiedad, pedir poco (una charla de 2 min), sin
# lenguaje de inmobiliaria, nada inventado, pocos toques (máx 4 / 45 días),
# respeto inmediato del "no", y el CRM nunca envía — solo prepara y abre
# WhatsApp para que el agente decida.

TIPOS_DV   = ("depto", "ph", "casa", "terreno", "local", "otro")
ESTADOS_DV = (
    "nuevo", "en_contacto", "conversacion", "llamada_hecha", "autorizacion",
    "captada", "en_pausa", "no_contactar", "vendida_por_dueno", "descartada",
)
ENFOQUES_DV = ("comprador", "cambio_precio", "vende_para_comprar", "zona", "cierre")

# Tabla editable de barrios limítrofes (CABA + zona norte GBA que trabaja el
# equipo). Ampliar acá a medida que se agreguen zonas nuevas.
BARRIOS_LIMITROFES_DV = {
    "villa urquiza":    ["belgrano", "nunez", "saavedra", "colegiales", "villa pueyrredon"],
    "belgrano":         ["villa urquiza", "nunez", "colegiales", "palermo"],
    "nunez":            ["belgrano", "saavedra", "villa urquiza"],
    "saavedra":         ["nunez", "villa urquiza", "coghlan"],
    "palermo":          ["belgrano", "recoleta", "colegiales", "villa crespo", "barrio norte"],
    "recoleta":         ["palermo", "barrio norte", "balvanera"],
    "barrio norte":     ["recoleta", "palermo", "balvanera"],
    "villa devoto":     ["villa del parque", "villa pueyrredon", "monte castro"],
    "villa del parque": ["villa devoto", "villa urquiza", "agronomia"],
    "villa pueyrredon":  ["villa devoto", "villa urquiza", "coghlan"],
    "caballito":        ["villa crespo", "almagro", "flores"],
    "pilar":            [],
}

# Lenguaje prohibido en el primer contacto (principio 4) y marcas que nunca
# se mencionan en el mensaje generado (principio 5) — configurable acá.
DV_PALABRAS_PROHIBIDAS = [
    "exclusiva", "exclusividad", "captación", "captacion", "cartera",
    "tasación sin cargo", "tasacion sin cargo", "te ofrecemos", "ofrecemos",
    "oportunidad única", "oportunidad unica", "somos líderes", "somos lideres",
    "nuestro equipo", "equipo de profesionales", "líderes del mercado", "lideres del mercado",
]
DV_MARCAS_PROHIBIDAS = ["MT90", "MT90 Tracción", "MT90 Traccion", "Remax", "RE/MAX", "JRC", "JRC Inmobiliaria"]


def _dv_normalizar_barrio(b):
    return (b or "").strip().lower().replace("-", " ")


def _dv_calcular_coincidencia(prop, busq):
    """Puntaje 0-100 + motivos legibles, o None si hay un filtro excluyente
    (tipo que no calza, fuera de zona, precio muy por encima, rasgo
    excluyente faltante). Ver sección 4 de la spec."""
    motivos = []
    puntaje = 0

    tipo_prop = (prop.get("tipo") or "").strip().lower()
    tipo_busq = (busq.get("tipo") or "").strip().lower()
    if tipo_busq and tipo_prop and tipo_busq != tipo_prop:
        return None
    if tipo_prop and tipo_busq:
        puntaje += 15
        motivos.append("mismo tipo de propiedad")

    barrio_prop = _dv_normalizar_barrio(prop.get("barrio"))
    barrios_busq = [_dv_normalizar_barrio(b) for b in (busq.get("barrios") or [])]
    if barrios_busq:
        if barrio_prop in barrios_busq:
            puntaje += 35
            motivos.append("mismo barrio")
        elif any(
            barrio_prop in BARRIOS_LIMITROFES_DV.get(b, []) or b in BARRIOS_LIMITROFES_DV.get(barrio_prop, [])
            for b in barrios_busq
        ):
            puntaje += 18
            motivos.append("barrio limítrofe")
        else:
            return None

    precio_prop = prop.get("precio_publicado_actual")
    moneda_prop = (prop.get("moneda") or "USD").upper()
    moneda_busq = (busq.get("moneda") or "USD").upper()
    pmax = busq.get("presupuesto_max")
    if precio_prop is not None and pmax is not None and moneda_prop == moneda_busq:
        if precio_prop <= pmax:
            puntaje += 25
            motivos.append("precio dentro del presupuesto")
        elif precio_prop <= pmax * 1.10:
            puntaje += 12
            motivos.append("precio hasta 10% sobre el presupuesto")
        else:
            return None

    amb_prop, amb_busq = prop.get("ambientes"), busq.get("ambientes")
    if amb_prop is not None and amb_busq is not None:
        if amb_prop == amb_busq:
            puntaje += 15
            motivos.append("mismos ambientes")
        elif abs(amb_prop - amb_busq) == 1:
            puntaje += 7
            motivos.append("ambientes similares (±1)")

    rasgos_excl = [r.strip().lower() for r in (busq.get("rasgos_excluyentes") or [])]
    rasgos_prop = [r.strip().lower() for r in (prop.get("rasgos") or [])]
    for r in rasgos_excl:
        if r not in rasgos_prop:
            return None

    return (min(puntaje, 100), motivos)


def _dv_perfil_busqueda_anon(b):
    """Perfil SIN datos del comprador (nunca nombre/teléfono) para pasarle
    al generador de mensajes — principio 'privacidad' de la sección 4."""
    partes = []
    tipo, amb = b.get("tipo"), b.get("ambientes")
    if amb and tipo:
        partes.append(f"{tipo} de {amb} ambientes")
    elif tipo:
        partes.append(tipo)
    barrios = b.get("barrios") or []
    if barrios:
        partes.append("en " + "/".join(barrios))
    pmax = b.get("presupuesto_max")
    if pmax:
        partes.append(f"presupuesto hasta {b.get('moneda', 'USD')} {int(pmax):,}".replace(",", "."))
    rasgos = b.get("rasgos_excluyentes") or []
    if rasgos:
        partes.append("necesita " + ", ".join(rasgos))
    return "Alguien que busca " + ", ".join(partes) if partes else "Alguien con una búsqueda activa en la zona"


def _dv_recalcular_coincidencias_propiedad(pid):
    """Recalcula las coincidencias de UNA propiedad contra todas las
    búsquedas activas del equipo (no solo las del mismo agente — una
    búsqueda de otro agente también puede calzar)."""
    rp = _req.get(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers=_supa_hdrs(), params={"id": f"eq.{pid}", "select": "*"}, timeout=10,
    )
    if not rp.ok or not rp.json():
        return
    prop = rp.json()[0]
    _req.delete(
        f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
        headers={**_supa_hdrs(), "Prefer": ""},
        params={"propiedad_id": f"eq.{pid}", "estado": "eq.sugerida"}, timeout=10,
    )
    if prop.get("estado") in ("no_contactar", "descartada", "vendida_por_dueno"):
        return
    rb = _req.get(
        f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
        headers=_supa_hdrs(), params={"activa": "eq.true", "select": "*"}, timeout=10,
    )
    busquedas = rb.json() if rb.ok else []
    filas = []
    for b in busquedas:
        res = _dv_calcular_coincidencia(prop, b)
        if res and res[0] >= 60:
            filas.append({"propiedad_id": pid, "busqueda_id": b["id"], "puntaje": res[0], "motivos": res[1], "estado": "sugerida"})
    if filas:
        _req.post(
            f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"}, json=filas, timeout=10,
        )


def _dv_recalcular_coincidencias_busqueda(bid):
    """Misma lógica pero disparada desde una búsqueda nueva/editada: la
    cruza contra todas las propiedades activas del equipo."""
    rb = _req.get(
        f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
        headers=_supa_hdrs(), params={"id": f"eq.{bid}", "select": "*"}, timeout=10,
    )
    if not rb.ok or not rb.json():
        return
    busq = rb.json()[0]
    _req.delete(
        f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
        headers={**_supa_hdrs(), "Prefer": ""},
        params={"busqueda_id": f"eq.{bid}", "estado": "eq.sugerida"}, timeout=10,
    )
    if not busq.get("activa"):
        return
    rp = _req.get(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers=_supa_hdrs(),
        params={"select": "*", "estado": "not.in.(no_contactar,descartada,vendida_por_dueno)"}, timeout=15,
    )
    props = rp.json() if rp.ok else []
    filas = []
    for p in props:
        res = _dv_calcular_coincidencia(p, busq)
        if res and res[0] >= 60:
            filas.append({"propiedad_id": p["id"], "busqueda_id": bid, "puntaje": res[0], "motivos": res[1], "estado": "sugerida"})
    if filas:
        _req.post(
            f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"}, json=filas, timeout=10,
        )


def _dv_validar_variante(texto, enfoque, tiene_coincidencia, oficina):
    """Validación servidor post-generación (sección 7.6). Devuelve None si
    está OK, o el motivo del rechazo."""
    if not texto or not texto.strip():
        return "mensaje vacío"
    if len(texto) > 280:
        return "supera 280 caracteres"
    bajo = texto.lower()
    for p in DV_PALABRAS_PROHIBIDAS:
        if p in bajo:
            return f'contiene lenguaje de inmobiliaria prohibido: "{p}"'
    for m in DV_MARCAS_PROHIBIDAS + ([oficina] if oficina else []):
        if m and m.lower() in bajo:
            return f'menciona una marca/oficina: "{m}"'
    if enfoque == "comprador" and not tiene_coincidencia:
        return "enfoque 'comprador' sin coincidencia real"
    return None


def _dv_system_prompt(nombre_agente, estilo):
    base = f"""Sos el asistente de redacción de {nombre_agente}, agente inmobiliario/a en Buenos Aires.
Escribís mensajes de WhatsApp para propietarios que venden por su cuenta ("dueño vende").
Estas personas conocen el proceso inmobiliario y rechazan los mensajes de inmobiliarias.
Tu trabajo es escribir como una persona real, atenta y respetuosa, que tiene algo
concreto y relevante para decirle a ESTE propietario.

Reglas obligatorias:
- Español rioplatense, con voseo. Tono cálido, natural y breve.
- Máximo 280 caracteres. Sin listas, sin saludos largos, sin firma formal.
- Incluí al menos UN detalle específico de la propiedad (barrio, calle, ambientes o un rasgo).
- El objetivo es pedir una conversación corta (por ejemplo, 2 minutos), nada más.
- No uses: "exclusiva", "captación", "cartera", "tasación sin cargo", "te ofrecemos",
  "oportunidad", "somos", "nuestro equipo", ni lenguaje publicitario.
- No menciones el nombre de ninguna inmobiliaria ni marca en este mensaje.
- Nunca te hagas pasar por comprador, vecino o particular. No niegues ser agente.
- No inventes compradores, cifras ni datos de mercado. Usá solo lo que está en el contexto.
- Si es un seguimiento, aportá algo NUEVO respecto de los mensajes anteriores.
- Como máximo un emoji, y solo si suma naturalidad.
- Variá la estructura entre las 3 variantes: no empieces todas igual.
"""
    if estilo:
        base += f"\nEstilo personal de {nombre_agente}: {estilo}\n"
    base += '\nDevolvé solo un JSON: {"variantes": ["...", "...", "..."]}'
    return base


def _dv_contexto_usuario(prop, enfoque, numero_toque, interacciones_prev, perfil_coincidencia):
    partes = [
        f"Propietario: {prop.get('_nombre_pila') or 'sin nombre'}",
        f"Barrio: {prop.get('barrio')}",
        f"Calle de referencia: {prop.get('calle_referencia') or 'no especificada'}",
        f"Tipo: {prop.get('tipo')}, {prop.get('ambientes') or '?'} ambientes",
        f"Rasgos: {', '.join(prop.get('rasgos') or []) or 'ninguno cargado'}",
        f"Precio publicado: {prop.get('moneda')} {prop.get('precio_publicado_actual') or 'no especificado'}",
        f"Días publicada: {prop.get('_dias_publicada')}",
        f"Enfoque elegido: {enfoque}",
        f"Número de toque: {numero_toque}",
    ]
    if perfil_coincidencia:
        partes.append(f"Búsqueda real que coincide: {perfil_coincidencia}")
    if interacciones_prev:
        partes.append("Interacciones previas con este propietario (para no repetir y aportar algo nuevo):")
        for it in interacciones_prev:
            txt = it.get("mensaje_enviado") or it.get("mensaje_sugerido") or ""
            partes.append(f"- Toque {it.get('numero_toque')}, enfoque {it.get('enfoque')}: \"{txt}\" → resultado: {it.get('resultado') or 'sin registrar'}")
    return "\n".join(partes)


def _dv_parse_json_variantes(texto):
    try:
        m = re.search(r"\{.*\}", texto, re.DOTALL)
        obj = json.loads(m.group(0) if m else texto)
        return [v.strip() for v in (obj.get("variantes") or []) if isinstance(v, str) and v.strip()]
    except Exception:
        return []


# ── Propiedades ──────────────────────────────────────────────────────────

@app.route("/duenovende/propiedades/previsualizar", methods=["POST"])
@login_required
def dv_previsualizar():
    """Reutiliza el mismo extractor de 'Cliente vota' — pega un link, trae
    lo que se pueda por Open Graph. Nunca scraping masivo de portales."""
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return {"error": "Falta la URL"}, 400
    try:
        info = acm_scraper.extraer_propiedad_de_url(url)
    except Exception as e:
        return {"error": str(e)}, 500
    return info


@app.route("/duenovende/propiedades", methods=["GET"])
@login_required
def dv_listar_propiedades():
    agente_key = session.get("agente_key", "")
    params = {"agente": f"eq.{agente_key}", "select": "*", "order": "updated_at.desc"}
    if request.args.get("barrio"):
        params["barrio"] = f"eq.{request.args.get('barrio')}"
    if request.args.get("estado"):
        params["estado"] = f"eq.{request.args.get('estado')}"
    r = _req.get(f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende", headers=_supa_hdrs(), params=params, timeout=15)
    if not r.ok:
        return {"error": r.text}, 500
    props = r.json()

    ids = [p["id"] for p in props]
    coincidencias_count = {}
    if ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
            headers=_supa_hdrs(),
            params={"propiedad_id": f"in.({','.join(str(i) for i in ids)})", "estado": "neq.descartada", "select": "propiedad_id"},
            timeout=15,
        )
        if rc.ok:
            for row in rc.json():
                coincidencias_count[row["propiedad_id"]] = coincidencias_count.get(row["propiedad_id"], 0) + 1

    for p in props:
        p["dias_publicada"] = _dias_desde(str(p.get("fecha_primera_vista") or ""))
        p["coincidencias_count"] = coincidencias_count.get(p["id"], 0)

    dias_min = request.args.get("dias_publicada_min")
    con_coincidencia = request.args.get("con_coincidencia")
    if dias_min:
        props = [p for p in props if (p["dias_publicada"] or 0) >= int(dias_min)]
    if con_coincidencia == "1":
        props = [p for p in props if p["coincidencias_count"] > 0]

    return {"propiedades": props}


@app.route("/duenovende/propiedades/<int:pid>", methods=["GET"])
@login_required
def dv_ficha_propiedad(pid):
    agente_key = session.get("agente_key", "")
    rp = _req.get(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers=_supa_hdrs(), params={"id": f"eq.{pid}", "agente": f"eq.{agente_key}", "select": "*"}, timeout=10,
    )
    if not rp.ok or not rp.json():
        return {"error": "No encontrada"}, 404
    prop = rp.json()[0]
    prop["dias_publicada"] = _dias_desde(str(prop.get("fecha_primera_vista") or ""))

    rc = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers=_supa_hdrs(), params={"id": f"eq.{prop['contacto_id']}", "select": "*"}, timeout=10,
    )
    contacto = rc.json()[0] if rc.ok and rc.json() else None

    rh = _req.get(
        f"{SUPABASE_URL}/rest/v1/historial_precio_propiedad",
        headers=_supa_hdrs(), params={"propiedad_id": f"eq.{pid}", "select": "*", "order": "fecha.asc"}, timeout=10,
    )
    historial = rh.json() if rh.ok else []

    ri = _req.get(
        f"{SUPABASE_URL}/rest/v1/interacciones_propiedad",
        headers=_supa_hdrs(), params={"propiedad_id": f"eq.{pid}", "select": "*", "order": "fecha.desc"}, timeout=10,
    )
    interacciones = ri.json() if ri.ok else []

    rco = _req.get(
        f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
        headers=_supa_hdrs(), params={"propiedad_id": f"eq.{pid}", "estado": "neq.descartada", "select": "*", "order": "puntaje.desc"}, timeout=10,
    )
    coincidencias = []
    for c in (rco.json() if rco.ok else []):
        rb = _req.get(
            f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
            headers=_supa_hdrs(), params={"id": f"eq.{c['busqueda_id']}", "select": "*"}, timeout=10,
        )
        b = rb.json()[0] if rb.ok and rb.json() else {}
        coincidencias.append({**c, "perfil": _dv_perfil_busqueda_anon(b)})

    return {"propiedad": prop, "contacto": contacto, "historial_precio": historial, "interacciones": interacciones, "coincidencias": coincidencias}


@app.route("/duenovende/propiedades", methods=["POST"])
@login_required
def dv_crear_propiedad():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    contacto_id = data.get("contacto_id")
    barrio = (data.get("barrio") or "").strip().lower()
    tipo = (data.get("tipo") or "").strip().lower()
    if not contacto_id:
        return {"error": "Falta contacto_id"}, 400
    if not barrio:
        return {"error": "Falta barrio"}, 400
    if tipo not in TIPOS_DV:
        return {"error": "Tipo inválido"}, 400

    fila = {
        "agente": agente_key, "contacto_id": contacto_id, "barrio": barrio,
        "calle_referencia": data.get("calle_referencia"), "tipo": tipo,
        "ambientes": data.get("ambientes"), "dormitorios": data.get("dormitorios"),
        "m2_cubiertos": data.get("m2_cubiertos"), "m2_totales": data.get("m2_totales"),
        "rasgos": data.get("rasgos") or [], "moneda": (data.get("moneda") or "USD").upper(),
        "precio_publicado_actual": data.get("precio_publicado_actual"),
        "fuente": data.get("fuente"), "link_aviso": data.get("link_aviso"),
        "notas_agente": data.get("notas_agente"), "estado": "nuevo",
    }
    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers={**_supa_hdrs(), "Prefer": "return=representation"}, json=fila, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    prop = r.json()[0]

    if prop.get("precio_publicado_actual") is not None:
        _req.post(
            f"{SUPABASE_URL}/rest/v1/historial_precio_propiedad",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            json={"propiedad_id": prop["id"], "precio": prop["precio_publicado_actual"], "moneda": prop["moneda"]}, timeout=10,
        )

    _dv_recalcular_coincidencias_propiedad(prop["id"])
    return {"ok": True, "propiedad": prop}


@app.route("/duenovende/propiedades/<int:pid>", methods=["PUT"])
@login_required
def dv_editar_propiedad(pid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    data.pop("id", None); data.pop("agente", None); data.pop("contacto_id", None)

    precio_nuevo = data.get("precio_publicado_actual")
    if precio_nuevo is not None:
        rp = _req.get(
            f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
            headers=_supa_hdrs(), params={"id": f"eq.{pid}", "agente": f"eq.{agente_key}", "select": "precio_publicado_actual,moneda"}, timeout=10,
        )
        actual = rp.json()[0] if rp.ok and rp.json() else {}
        if actual and actual.get("precio_publicado_actual") != precio_nuevo:
            _req.post(
                f"{SUPABASE_URL}/rest/v1/historial_precio_propiedad",
                headers={**_supa_hdrs(), "Prefer": "return=minimal"},
                json={"propiedad_id": pid, "precio": precio_nuevo, "moneda": data.get("moneda") or actual.get("moneda") or "USD"}, timeout=10,
            )

    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{pid}", "agente": f"eq.{agente_key}"}, json=data, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500

    if any(k in data for k in ("precio_publicado_actual", "barrio", "tipo", "ambientes", "rasgos")):
        _dv_recalcular_coincidencias_propiedad(pid)
    return {"ok": True}


@app.route("/duenovende/propiedades/<int:pid>/no_contactar", methods=["POST"])
@login_required
def dv_no_contactar(pid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    motivo = (data.get("motivo") or "Pidió no ser contactado").strip()
    rp = _req.get(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers=_supa_hdrs(), params={"id": f"eq.{pid}", "agente": f"eq.{agente_key}", "select": "contacto_id"}, timeout=10,
    )
    if not rp.ok or not rp.json():
        return {"error": "Propiedad no encontrada"}, 404
    contacto_id = rp.json()[0]["contacto_id"]
    _req.patch(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"}, params={"id": f"eq.{contacto_id}"},
        json={"no_contactar": True, "motivo_no_contactar": motivo}, timeout=10,
    )
    _req.patch(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"}, params={"id": f"eq.{pid}"},
        json={"estado": "no_contactar"}, timeout=10,
    )
    _req.delete(
        f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
        headers={**_supa_hdrs(), "Prefer": ""}, params={"propiedad_id": f"eq.{pid}", "estado": "eq.sugerida"}, timeout=10,
    )
    return {"ok": True}


# ── Búsquedas de comprador ───────────────────────────────────────────────

@app.route("/duenovende/busquedas", methods=["GET"])
@login_required
def dv_listar_busquedas():
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
        headers=_supa_hdrs(), params={"agente": f"eq.{agente_key}", "select": "*", "order": "created_at.desc"}, timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"busquedas": r.json()}


@app.route("/duenovende/busquedas", methods=["POST"])
@login_required
def dv_crear_busqueda():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    contacto_id = data.get("contacto_id")
    barrios = [b.strip().lower() for b in (data.get("barrios") or []) if b and b.strip()]
    if not contacto_id:
        return {"error": "Falta contacto_id"}, 400
    if not barrios:
        return {"error": "Agregá al menos un barrio"}, 400
    fila = {
        "agente": agente_key, "contacto_id": contacto_id, "barrios": barrios,
        "tipo": (data.get("tipo") or "").strip().lower() or None,
        "presupuesto_min": data.get("presupuesto_min"), "presupuesto_max": data.get("presupuesto_max"),
        "moneda": (data.get("moneda") or "USD").upper(),
        "ambientes": data.get("ambientes"), "dormitorios": data.get("dormitorios"),
        "rasgos_excluyentes": data.get("rasgos_excluyentes") or [],
        "notas": data.get("notas"), "activa": True,
    }
    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
        headers={**_supa_hdrs(), "Prefer": "return=representation"}, json=fila, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    busq = r.json()[0]
    _dv_recalcular_coincidencias_busqueda(busq["id"])
    return {"ok": True, "busqueda": busq}


@app.route("/duenovende/busquedas/<int:bid>", methods=["PUT"])
@login_required
def dv_editar_busqueda(bid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    data.pop("id", None); data.pop("agente", None); data.pop("contacto_id", None)
    if "barrios" in data:
        data["barrios"] = [b.strip().lower() for b in (data["barrios"] or []) if b and b.strip()]
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{bid}", "agente": f"eq.{agente_key}"}, json=data, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    _dv_recalcular_coincidencias_busqueda(bid)
    return {"ok": True}


# ── Mensaje sugerido (IA) ────────────────────────────────────────────────

@app.route("/duenovende/propiedades/<int:pid>/mensaje", methods=["POST"])
@login_required
def dv_generar_mensaje(pid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    enfoque = (data.get("enfoque") or "").strip()
    if enfoque not in ENFOQUES_DV:
        return {"error": "Enfoque inválido"}, 400

    rp = _req.get(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers=_supa_hdrs(), params={"id": f"eq.{pid}", "agente": f"eq.{agente_key}", "select": "*"}, timeout=10,
    )
    if not rp.ok or not rp.json():
        return {"error": "Propiedad no encontrada"}, 404
    prop = rp.json()[0]

    rc = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers=_supa_hdrs(), params={"id": f"eq.{prop['contacto_id']}", "select": "*"}, timeout=10,
    )
    contacto = rc.json()[0] if rc.ok and rc.json() else {}
    if contacto.get("no_contactar"):
        return {"error": "Este contacto pidió que no le escriban — no se puede generar mensaje."}, 403

    ri = _req.get(
        f"{SUPABASE_URL}/rest/v1/interacciones_propiedad",
        headers=_supa_hdrs(), params={"propiedad_id": f"eq.{pid}", "select": "*", "order": "fecha.desc"}, timeout=10,
    )
    interacciones = ri.json() if ri.ok else []
    numero_toque = len(interacciones) + 1
    if numero_toque == 1 and enfoque == "cierre":
        return {"error": "El primer contacto no puede ser de cierre"}, 400

    coincidencia, perfil_coincidencia = None, None
    if enfoque == "comprador":
        rco = _req.get(
            f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
            headers=_supa_hdrs(),
            params={"propiedad_id": f"eq.{pid}", "estado": "neq.descartada", "select": "*", "order": "puntaje.desc", "limit": "1"},
            timeout=10,
        )
        cs = rco.json() if rco.ok else []
        if not cs:
            return {"error": "No hay una coincidencia real con una búsqueda activa — no se puede usar el enfoque 'comprador'."}, 400
        coincidencia = cs[0]
        rb = _req.get(
            f"{SUPABASE_URL}/rest/v1/busquedas_comprador",
            headers=_supa_hdrs(), params={"id": f"eq.{coincidencia['busqueda_id']}", "select": "*"}, timeout=10,
        )
        b = rb.json()[0] if rb.ok and rb.json() else {}
        perfil_coincidencia = _dv_perfil_busqueda_anon(b)

    agente_row = obtener_agentes().get(agente_key, {})
    nombre_agente = agente_row.get("nombre") or agente_key
    oficina = agente_row.get("oficina") or ""
    estilo = agente_row.get("estilo_mensaje") or ""

    prop["_nombre_pila"] = ((contacto.get("nombre") or "").split(" ")[0]) or None
    prop["_dias_publicada"] = _dias_desde(str(prop.get("fecha_primera_vista") or ""))

    system = _dv_system_prompt(nombre_agente, estilo)
    contexto = _dv_contexto_usuario(prop, enfoque, numero_toque, interacciones[:3], perfil_coincidencia)

    def _llamar():
        try:
            resp = client.messages.create(
                model=cfg.MODELO, max_tokens=700, system=system,
                messages=[{"role": "user", "content": contexto}],
            )
            texto = resp.content[0].text if resp.content else ""
            return _dv_parse_json_variantes(texto)
        except Exception as e:
            print(f"[dv_generar_mensaje] {e}")
            return []

    crudas = _llamar()
    validas = []
    for v in crudas:
        if not _dv_validar_variante(v, enfoque, bool(coincidencia), oficina):
            validas.append(v)
    if len(validas) < 3 and len(validas) < len(crudas):
        for v in _llamar():
            if v not in validas and not _dv_validar_variante(v, enfoque, bool(coincidencia), oficina):
                validas.append(v)
    validas = validas[:3]
    if not validas:
        return {"error": "No se pudo generar un mensaje que cumpla las reglas. Probá de nuevo."}, 500

    return {
        "variantes": validas, "enfoque": enfoque, "numero_toque": numero_toque,
        "coincidencia": ({"motivos": coincidencia.get("motivos"), "perfil": perfil_coincidencia} if coincidencia else None),
    }


# ── Interacciones ────────────────────────────────────────────────────────

@app.route("/duenovende/propiedades/<int:pid>/interacciones", methods=["POST"])
@login_required
def dv_crear_interaccion(pid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    canal = (data.get("canal") or "").strip()
    enfoque = (data.get("enfoque") or "").strip()
    resultado = (data.get("resultado") or "").strip() or None
    forzar = bool(data.get("forzar"))
    if canal not in ("whatsapp", "llamada", "en_persona"):
        return {"error": "Canal inválido"}, 400

    rp = _req.get(
        f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
        headers=_supa_hdrs(), params={"id": f"eq.{pid}", "agente": f"eq.{agente_key}", "select": "*"}, timeout=10,
    )
    if not rp.ok or not rp.json():
        return {"error": "Propiedad no encontrada"}, 404
    prop = rp.json()[0]

    ri = _req.get(
        f"{SUPABASE_URL}/rest/v1/interacciones_propiedad",
        headers=_supa_hdrs(), params={"propiedad_id": f"eq.{pid}", "select": "*", "order": "fecha.desc", "limit": "1"}, timeout=10,
    )
    previas = ri.json() if ri.ok else []
    if previas and not forzar:
        dias = _dias_desde(str(previas[0].get("fecha") or "")[:10])
        if dias is not None and dias < 7:
            return {"error": "Menos de 7 días desde el último toque con este propietario.", "requiere_confirmacion": True}, 409

    rc = _req.get(
        f"{SUPABASE_URL}/rest/v1/interacciones_propiedad",
        headers=_supa_hdrs(), params={"propiedad_id": f"eq.{pid}", "select": "id"}, timeout=10,
    )
    numero_toque = (len(rc.json()) if rc.ok else 0) + 1

    fila = {
        "propiedad_id": pid, "canal": canal, "enfoque": enfoque, "numero_toque": numero_toque,
        "mensaje_sugerido": data.get("mensaje_sugerido"), "mensaje_enviado": data.get("mensaje_enviado"),
        "resultado": resultado, "notas": data.get("notas"),
    }
    ri2 = _req.post(
        f"{SUPABASE_URL}/rest/v1/interacciones_propiedad",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"}, json=fila, timeout=10,
    )
    if not ri2.ok:
        return {"error": ri2.text}, 500

    nuevo_estado = None
    if resultado == "no_contactar":
        nuevo_estado = "no_contactar"
        _req.patch(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"}, params={"id": f"eq.{prop['contacto_id']}"},
            json={"no_contactar": True, "motivo_no_contactar": "Pidió no ser contactado (Dueño Vende)"}, timeout=10,
        )
        _req.delete(
            f"{SUPABASE_URL}/rest/v1/coincidencias_propiedad",
            headers={**_supa_hdrs(), "Prefer": ""}, params={"propiedad_id": f"eq.{pid}", "estado": "eq.sugerida"}, timeout=10,
        )
    elif prop.get("estado") == "nuevo":
        nuevo_estado = "en_contacto"
    elif canal == "llamada":
        nuevo_estado = "llamada_hecha"
    elif resultado in ("positivo", "neutro") and prop.get("estado") == "en_contacto":
        nuevo_estado = "conversacion"

    if nuevo_estado:
        _req.patch(
            f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"}, params={"id": f"eq.{pid}"},
            json={"estado": nuevo_estado}, timeout=10,
        )

    return {"ok": True, "numero_toque": numero_toque}


# ══════════════════════════════════════════════════════════════════════
#  VISITAS QUE CIERRAN — Fase 1
# ══════════════════════════════════════════════════════════════════════
# Se apoya en lo que ya existe: la propiedad es propiedades_dueno_vende
# (no se crea una entidad "Propiedad" separada), el comprador es un
# contacto normal, y la temperatura caliente/tibio/frío sigue siendo la
# de contactos.etapa — este módulo la LEE y SUGIERE cambios, nunca crea
# una escala paralela.

VQ_ESTADOS = ("agendada", "realizada", "cancelada", "no_asistio")


def _vq_mapear_etapa(e):
    """Mismo mapeo que mapEtapa() en crm-data.jsx — para comparar la
    etapa actual del contacto contra la que sugiere la precalificación."""
    e = (e or "").lower()
    if "caliente" in e:
        return "caliente"
    if "media" in e or "tibio" in e:
        return "media"
    if "fria" in e or "fría" in e:
        return "fria"
    return "sin"


def _vq_sugerir_etapa(precal):
    """Criterios configurables acá mismo. No inventa una escala nueva —
    devuelve una de las etapas que ya existen en el CRM (caliente/media/fria)
    según cómo y para cuándo compra el visitante."""
    compra = precal.get("precalificacion_compra") or ""
    timing = precal.get("precalificacion_timing") or ""
    if compra in ("ahorros", "credito_preaprobado") and timing in ("ya", "3_meses"):
        motivo_compra = "con ahorros" if compra == "ahorros" else "con crédito pre-aprobado"
        motivo_timing = "ya" if timing == "ya" else "en los próximos 3 meses"
        return "caliente", f"Dijo que compra {motivo_compra} y que se muda {motivo_timing} — ¿lo pasás a Caliente?"
    if timing == "explorando" or compra == "vendiendo_no_publicada":
        motivo = "está explorando, sin apuro" if timing == "explorando" else "depende de vender una propiedad que todavía ni publicó"
        return "fria", f"Dijo que {motivo} — ¿lo pasás a Fría?"
    return "media", "Las respuestas no suenan ni muy urgentes ni muy lejanas — ¿lo dejás en Media?"


def _vq_formatear_fecha(iso_str):
    try:
        d = datetime.datetime.fromisoformat((iso_str or "").replace("Z", "+00:00"))
        return d.strftime("%d/%m a las %H:%M")
    except Exception:
        return iso_str or ""


def _vq_mensaje_precalificacion(nombre, fecha_fmt):
    primer = (nombre or "").split(" ")[0]
    saludo = f"Hola {primer}!" if primer else "Hola!"
    return (
        f"{saludo} Te confirmo la visita del {fecha_fmt}. Para mostrarte lo que más te sirva: "
        "¿estás comprando con ahorros, con crédito o vendiendo otra propiedad? "
        "¿Y para cuándo necesitás mudarte?"
    )


VQ_MENSAJES_SEGUIMIENTO = {
    "precio": "¿Qué valor te parecería razonable para avanzar? Lo puedo conversar con el propietario.",
    "estado": "Te paso un estimado de lo que podría costar la reforma que mencionaste.",
    "financiacion": "¿Querés que veamos juntos las opciones de crédito?",
}


def _vq_mensaje_seguimiento(objecion, interes):
    if objecion in VQ_MENSAJES_SEGUIMIENTO:
        return VQ_MENSAJES_SEGUIMIENTO[objecion]
    if objecion in (None, "", "ninguna") and (interes or 0) >= 4:
        return "¿Qué te frenaría para hacer una oferta?"
    return "¿Cómo seguís pensando la propiedad que visitaste? Cualquier duda, estoy para ayudarte."


@app.route("/visitas", methods=["POST"])
@login_required
def vq_crear_visita():
    """Agendar una o varias visitas + precalificación (sección 3.1 de la
    spec) en el mismo paso. Una búsqueda de comprador puede terminar en
    varias propiedades del mismo recorrido (4, o más) — se cargan todas
    juntas, con una sola precalificación, porque es la misma persona
    respondiendo las mismas 3 preguntas, no tiene sentido repetirlas por
    cada propiedad. `propiedades` es una lista de {propiedad_id, fecha_hora};
    por compatibilidad también acepta un solo propiedad_id/fecha_hora sueltos."""
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    comprador_id = data.get("comprador_id")
    items = data.get("propiedades")
    if not items and data.get("propiedad_id") and data.get("fecha_hora"):
        items = [{"propiedad_id": data.get("propiedad_id"), "fecha_hora": data.get("fecha_hora")}]
    items = items or []
    if not comprador_id or not items:
        return {"error": "Faltan datos (comprador y al menos una propiedad con fecha)"}, 400

    filas = []
    for it in items:
        pid = it.get("propiedad_id")
        fh = (it.get("fecha_hora") or "").strip()
        if not pid or not fh:
            continue
        filas.append({
            "agente": agente_key, "propiedad_id": pid, "comprador_id": comprador_id,
            "fecha_hora": fh, "estado": "agendada",
            "precalificacion_compra": data.get("precalificacion_compra"),
            "precalificacion_timing": data.get("precalificacion_timing"),
            "precalificacion_competencia": data.get("precalificacion_competencia"),
        })
    if not filas:
        return {"error": "Ninguna propiedad tiene fecha válida"}, 400

    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/visitas",
        headers={**_supa_hdrs(), "Prefer": "return=representation"}, json=filas, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    visitas = r.json()

    sugerencia_etapa = None
    if data.get("precalificacion_compra") or data.get("precalificacion_timing"):
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers=_supa_hdrs(), params={"id": f"eq.{comprador_id}", "select": "etapa"}, timeout=10,
        )
        etapa_actual = rc.json()[0].get("etapa") if rc.ok and rc.json() else None
        etapa_sug, motivo = _vq_sugerir_etapa(data)
        if _vq_mapear_etapa(etapa_actual) != etapa_sug:
            sugerencia_etapa = {"etapa": etapa_sug, "motivo": motivo}

    rcc = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers=_supa_hdrs(), params={"id": f"eq.{comprador_id}", "select": "nombre,telefono"}, timeout=10,
    )
    comprador = rcc.json()[0] if rcc.ok and rcc.json() else {}
    if len(visitas) == 1:
        mensaje = _vq_mensaje_precalificacion(comprador.get("nombre"), _vq_formatear_fecha(visitas[0]["fecha_hora"]))
    else:
        primer = (comprador.get("nombre") or "").split(" ")[0]
        saludo = f"Hola {primer}!" if primer else "Hola!"
        mensaje = (
            f"{saludo} Te confirmo que coordinamos {len(visitas)} visitas para recorrer juntos. "
            "Para mostrarte lo que más te sirva en cada una: ¿estás comprando con ahorros, con crédito o vendiendo otra propiedad? "
            "¿Y para cuándo necesitás mudarte?"
        )

    return {
        "ok": True, "visita": visitas[0], "visitas": visitas,
        "sugerencia_etapa": sugerencia_etapa, "mensaje_precalificacion": mensaje, "comprador": comprador,
    }


@app.route("/visitas", methods=["GET"])
@login_required
def vq_listar_visitas():
    agente_key = session.get("agente_key", "")
    params = {"agente": f"eq.{agente_key}", "select": "*", "order": "fecha_hora.desc"}
    if request.args.get("estado"):
        params["estado"] = f"eq.{request.args.get('estado')}"
    if request.args.get("propiedad_id"):
        params["propiedad_id"] = f"eq.{request.args.get('propiedad_id')}"
    r = _req.get(f"{SUPABASE_URL}/rest/v1/visitas", headers=_supa_hdrs(), params=params, timeout=15)
    if not r.ok:
        return {"error": r.text}, 500
    visitas = r.json()

    prop_ids = sorted({v["propiedad_id"] for v in visitas})
    comp_ids = sorted({v["comprador_id"] for v in visitas})
    props, comps = {}, {}
    if prop_ids:
        rp = _req.get(
            f"{SUPABASE_URL}/rest/v1/propiedades_dueno_vende", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in prop_ids)})", "select": "id,barrio,tipo"}, timeout=15,
        )
        if rp.ok:
            props = {p["id"]: p for p in rp.json()}
    if comp_ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in comp_ids)})", "select": "id,nombre,telefono,etapa"}, timeout=15,
        )
        if rc.ok:
            comps = {c["id"]: c for c in rc.json()}
    for v in visitas:
        v["_propiedad"] = props.get(v["propiedad_id"])
        v["_comprador"] = comps.get(v["comprador_id"])
    return {"visitas": visitas}


@app.route("/visitas/<int:vid>", methods=["PUT"])
@login_required
def vq_editar_visita(vid):
    """Un solo endpoint para todo lo que se actualiza después de crear la
    visita: el checklist de salida (3 toques), cancelar/no-show, y marcar
    los seguimientos de 24hs/3 días como hechos."""
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    data.pop("id", None); data.pop("agente", None); data.pop("propiedad_id", None); data.pop("comprador_id", None)

    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/visitas",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{vid}", "agente": f"eq.{agente_key}"}, json=data, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500

    if data.get("estado") == "realizada":
        rv = _req.get(
            f"{SUPABASE_URL}/rest/v1/visitas", headers=_supa_hdrs(),
            params={"id": f"eq.{vid}", "select": "comprador_id"}, timeout=10,
        )
        comprador_id = rv.json()[0]["comprador_id"] if rv.ok and rv.json() else None
        _registrar_evento(agente_key, "visita", comprador_id)  # mismo evento que ya suma XP y cuenta para el Semáforo

    return {"ok": True}


@app.route("/visitas/seguimientos", methods=["GET"])
@login_required
def vq_seguimientos():
    """Visitas realizadas que ya están en ventana de seguimiento (24hs o,
    si el de 24hs ya se hizo y pasaron 3 días sin respuesta, el segundo)."""
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/visitas", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "estado": "eq.realizada", "select": "*", "order": "fecha_hora.desc"}, timeout=15,
    )
    visitas = r.json() if r.ok else []

    ahora = datetime.datetime.now(datetime.timezone.utc)
    candidatas = []
    for v in visitas:
        try:
            fh = datetime.datetime.fromisoformat((v.get("fecha_hora") or "").replace("Z", "+00:00"))
        except Exception:
            continue
        horas = (ahora - fh).total_seconds() / 3600
        if not v.get("seguimiento_24h_hecho") and horas >= 24:
            candidatas.append((v, "24h"))
        elif v.get("seguimiento_24h_hecho") and not v.get("seguimiento_3d_hecho") and horas >= 72:
            candidatas.append((v, "3d"))

    comp_ids = sorted({v["comprador_id"] for v, _ in candidatas})
    comps = {}
    if comp_ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in comp_ids)})", "select": "id,nombre,telefono"}, timeout=15,
        )
        if rc.ok:
            comps = {c["id"]: c for c in rc.json()}

    pendientes = [
        {
            "visita_id": v["id"], "tipo": tipo, "comprador": comps.get(v["comprador_id"]),
            "mensaje": _vq_mensaje_seguimiento(v.get("objecion_principal"), v.get("interes")),
        }
        for v, tipo in candidatas
    ]
    return {"pendientes": pendientes}


# ══════════════════════════════════════════════════════════════════════
#  CLUB DE REFERIDOS — Fase 1
# ══════════════════════════════════════════════════════════════════════
# Puntos fijos acá (configurables por agente recién en Fase 3, ver spec).
CLUB_PUNTOS_RECOMENDACION_RECIBIDA  = 100
CLUB_PUNTOS_RECOMENDACION_AVANZA    = 200   # una sola vez, al llegar a reunión/visita/tasación
CLUB_PUNTOS_RECOMENDACION_OPERACION = 1000
CLUB_PUNTOS_ENCUESTA                = 150
# Bonus inmediato por dejar un dato de contacto real del referido (no espera
# validación del agente, a diferencia del +200 de "avanza" — acá alcanza con
# que el dato objetivamente exista). Se suman entre sí si deja los dos.
CLUB_PUNTOS_REFERIDO_TELEFONO = 100
CLUB_PUNTOS_REFERIDO_EMAIL    = 50
CLUB_PUNTOS_BIENVENIDA        = 100  # una sola vez por contacto, al inscribirlo por primera vez

CLUB_ESTADOS_RECOMENDACION = ("recibida", "contactada", "reunion", "visita", "tasacion", "operacion", "descartada")
CLUB_ESTADOS_AVANZA = ("reunion", "visita", "tasacion")
CLUB_ESTADO_LABEL = {
    "recibida": "Recibida", "contactada": "Contactada", "reunion": "Reunión", "visita": "Visita",
    "tasacion": "Tasación", "operacion": "Operación", "descartada": "Descartada",
}
CLUB_MESES = ["enero","febrero","marzo","abril","mayo","junio","julio","agosto","septiembre","octubre","noviembre","diciembre"]


def _club_generar_token():
    return uuid.uuid4().hex  # 32 chars, 122 bits random — "imposible de adivinar" (spec 2.1)


def _club_registrar_movimiento(contacto_id, agente_key, puntos, motivo, referencia_id=None, nota=None):
    """No frena el flujo principal si falla — perder un movimiento de puntos
    no puede tirar abajo la creación/edición de una recomendación o encuesta."""
    try:
        _req.post(
            f"{SUPABASE_URL}/rest/v1/movimientos_puntos",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            json={"contacto_id": contacto_id, "agente": agente_key, "puntos": puntos, "motivo": motivo, "referencia_id": referencia_id, "nota": nota},
            timeout=10,
        )
    except Exception as e:
        print(f"[_club_registrar_movimiento] {motivo} para contacto {contacto_id}: {e}")


def _club_saldo(contacto_id):
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
        params={"contacto_id": f"eq.{contacto_id}", "select": "puntos"}, timeout=10,
    )
    return sum(f["puntos"] for f in (r.json() if r.ok else []))


def _club_ya_otorgado(referencia_id, motivo):
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
        params={"referencia_id": f"eq.{referencia_id}", "motivo": f"eq.{motivo}", "select": "id", "limit": "1"}, timeout=10,
    )
    return bool(r.ok and r.json())


def _club_vincular_o_crear_contacto_referido(agente_key, nombre, telefono, email):
    """Para un referido que llega con datos de contacto desde la encuesta:
    si ya existe un contacto del agente con ese teléfono o mail, lo
    reutiliza (no duplica); si no, crea uno nuevo mínimo. Nunca le manda
    nada — solo queda cargado para que el agente lo trabaje."""
    if telefono:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "telefono": f"eq.{telefono}", "select": "id", "limit": "1"}, timeout=10,
        )
        if r.ok and r.json():
            return r.json()[0]["id"]
    if email:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "email": f"eq.{email}", "select": "id", "limit": "1"}, timeout=10,
        )
        if r.ok and r.json():
            return r.json()[0]["id"]
    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/contactos", headers={**_supa_hdrs(), "Prefer": "return=representation"},
        json={"agente": agente_key, "nombre": nombre, "cliente": nombre, "telefono": telefono or "", "email": email}, timeout=10,
    )
    return r.json()[0]["id"] if r.ok and r.json() else None


def _club_soft_tint(hex_color):
    """Mismo blend que softTint() en crm-app.jsx (acercar al blanco ~86%)
    — para el fondo clarito del acento en modo claro (--acc2)."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    r = round(r + (255 - r) * 0.86)
    g = round(g + (255 - g) * 0.86)
    b = round(b + (255 - b) * 0.86)
    return "#{:02X}{:02X}{:02X}".format(r, g, b)


def _club_lighten_hex(hex_color, luminosidad_min, saturacion_min=0.35):
    """Sube la luminosidad en HSL manteniendo el tono — para que el color de
    cada agente tenga una versión legible en fondo oscuro sin tener que
    elegirla a mano por agente (los dos HTML de ejemplo la eligieron a ojo;
    esto da un resultado razonable para cualquier color que se cargue)."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255
    hh, ll, ss = colorsys.rgb_to_hls(r, g, b)
    ll = max(ll, luminosidad_min)
    ss = max(ss, saturacion_min)
    r2, g2, b2 = colorsys.hls_to_rgb(hh, ll, ss)
    return "#{:02X}{:02X}{:02X}".format(round(r2 * 255), round(g2 * 255), round(b2 * 255))


# ── Inscripción al club ──────────────────────────────────────────────────

@app.route("/club/contactos", methods=["GET"])
@login_required
def club_listar_contactos():
    agente_key = session.get("agente_key", "")
    todos, offset, PAGE = [], 0, 1000
    while True:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers={**_supa_hdrs(), "Range-Unit": "items", "Range": f"{offset}-{offset + PAGE - 1}"},
            params={"agente": f"eq.{agente_key}", "select": "id,nombre,telefono,club_activo,club_token,club_fecha_alta", "order": "club_activo.desc,nombre.asc"},
            timeout=15,
        )
        if not r.ok:
            return {"error": r.text}, 500
        pagina = r.json()
        todos.extend(pagina)
        if len(pagina) < PAGE:
            break
        offset += PAGE

    activos_ids = [c["id"] for c in todos if c["club_activo"]]
    saldos = {}
    if activos_ids:
        rm = _req.get(
            f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
            params={"contacto_id": f"in.({','.join(str(i) for i in activos_ids)})", "select": "contacto_id,puntos"}, timeout=15,
        )
        if rm.ok:
            for f in rm.json():
                saldos[f["contacto_id"]] = saldos.get(f["contacto_id"], 0) + f["puntos"]
    for c in todos:
        c["saldo"] = saldos.get(c["id"], 0)
    return {"contactos": todos}


@app.route("/club/contactos/<int:cid>/activar", methods=["POST"])
@login_required
def club_activar_contacto(cid):
    """Re-inscribir a alguien que ya estaba (ej. "Deshacer" después de
    sacarlo) reutiliza el mismo link — si tuviera que generar uno nuevo
    cada vez, invalidaría un link que ya pudo haberse compartido."""
    agente_key = session.get("agente_key", "")
    rprev = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}", "select": "club_token"}, timeout=10,
    )
    if not rprev.ok or not rprev.json():
        return {"error": "No encontrado"}, 404
    token = rprev.json()[0].get("club_token") or _club_generar_token()
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers={**_supa_hdrs(), "Prefer": "return=representation"},
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"},
        json={"club_activo": True, "club_fecha_alta": datetime.datetime.now().isoformat(), "club_token": token},
        timeout=10,
    )
    if not r.ok or not r.json():
        return {"error": r.text or "No encontrado"}, 500

    # Bienvenida: una sola vez por contacto, aunque lo saquen y lo vuelvan a
    # inscribir después (no se regala dos veces por ida y vuelta).
    rb = _req.get(
        f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
        params={"contacto_id": f"eq.{cid}", "motivo": "eq.bienvenida_club", "select": "id", "limit": "1"}, timeout=10,
    )
    bienvenida_otorgada = False
    if not (rb.ok and rb.json()):
        _club_registrar_movimiento(cid, agente_key, CLUB_PUNTOS_BIENVENIDA, "bienvenida_club")
        bienvenida_otorgada = True

    return {"ok": True, "club_token": r.json()[0]["club_token"], "bienvenida_otorgada": bienvenida_otorgada}


@app.route("/club/contactos/activar_lote", methods=["POST"])
@login_required
def club_activar_lote():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    hechos = 0
    for cid in ids:
        rprev = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}", "select": "club_token"}, timeout=10,
        )
        token = (rprev.json()[0].get("club_token") if rprev.ok and rprev.json() else None) or _club_generar_token()
        r = _req.patch(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"},
            json={"club_activo": True, "club_fecha_alta": datetime.datetime.now().isoformat(), "club_token": token},
            timeout=10,
        )
        if r.ok:
            hechos += 1
            rb = _req.get(
                f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
                params={"contacto_id": f"eq.{cid}", "motivo": "eq.bienvenida_club", "select": "id", "limit": "1"}, timeout=10,
            )
            if not (rb.ok and rb.json()):
                _club_registrar_movimiento(cid, agente_key, CLUB_PUNTOS_BIENVENIDA, "bienvenida_club")
    return {"ok": True, "hechos": hechos, "total": len(ids)}


@app.route("/club/contactos/<int:cid>/desactivar", methods=["POST"])
@login_required
def club_desactivar_contacto(cid):
    agente_key = session.get("agente_key", "")
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"}, json={"club_activo": False}, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


@app.route("/club/contactos/<int:cid>/regenerar_token", methods=["POST"])
@login_required
def club_regenerar_token(cid):
    agente_key = session.get("agente_key", "")
    token = _club_generar_token()
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers={**_supa_hdrs(), "Prefer": "return=representation"},
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"}, json={"club_token": token}, timeout=10,
    )
    if not r.ok or not r.json():
        return {"error": "No encontrado"}, 404
    return {"ok": True, "club_token": token}


# ── Perfil del club del agente (color + teléfono para el link de WhatsApp) ─

@app.route("/club/perfil", methods=["GET"])
@login_required
def club_get_perfil():
    agente_key = session.get("agente_key", "")
    ag = obtener_agentes().get(agente_key, {})
    return {
        "color": ag.get("club_color_primario") or "#E0633A",
        "telefono": ag.get("club_telefono") or "",
        "nombre_club": ag.get("club_nombre") or "",
        "mensaje_envio": ag.get("club_mensaje_envio") or "",
        "mensaje_video": ag.get("club_mensaje_video") or "",
        "tiene_video": bool(ag.get("club_video_url")),
        "video_poster": ag.get("club_video_poster_url") or "",
    }


@app.route("/club/perfil", methods=["PUT"])
@login_required
def club_set_perfil():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    cambios = {}
    if "color" in data:
        color = (data.get("color") or "").strip()
        if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            return {"error": "Color inválido (formato #RRGGBB)"}, 400
        cambios["club_color_primario"] = color or None
    if "telefono" in data:
        cambios["club_telefono"] = (data.get("telefono") or "").strip() or None
    if "nombre_club" in data:
        cambios["club_nombre"] = (data.get("nombre_club") or "").strip() or None
    if "mensaje_envio" in data:
        cambios["club_mensaje_envio"] = (data.get("mensaje_envio") or "").strip() or None
    if "mensaje_video" in data:
        cambios["club_mensaje_video"] = (data.get("mensaje_video") or "").strip() or None
    if not cambios:
        return {"error": "Nada para actualizar"}, 400
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/agentes", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"key": f"eq.{agente_key}"}, json=cambios, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    obtener_agentes(forzar=True)
    return {"ok": True}


# ── Beneficios (catálogo por agente) ─────────────────────────────────────

@app.route("/club/beneficios", methods=["GET"])
@login_required
def club_listar_beneficios():
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/beneficios", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "*", "order": "costo_puntos.asc"}, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"beneficios": r.json()}


@app.route("/club/beneficios", methods=["POST"])
@login_required
def club_crear_beneficio():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    nombre = (data.get("nombre") or "").strip()
    costo = data.get("costo_puntos")
    if not nombre or not costo:
        return {"error": "Falta nombre o costo en puntos"}, 400
    fila = {
        "agente": agente_key, "nombre": nombre, "descripcion": data.get("descripcion"),
        "costo_puntos": int(costo), "activo": True, "stock": data.get("stock"),
    }
    r = _req.post(f"{SUPABASE_URL}/rest/v1/beneficios", headers={**_supa_hdrs(), "Prefer": "return=representation"}, json=fila, timeout=10)
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True, "beneficio": r.json()[0]}


@app.route("/club/beneficios/<int:bid>", methods=["PUT"])
@login_required
def club_editar_beneficio(bid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    cambios = {k: data[k] for k in ("nombre", "descripcion", "costo_puntos", "activo", "stock") if k in data}
    if not cambios:
        return {"error": "Nada para actualizar"}, 400
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/beneficios", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{bid}", "agente": f"eq.{agente_key}"}, json=cambios, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


@app.route("/club/beneficios/<int:bid>", methods=["DELETE"])
@login_required
def club_eliminar_beneficio(bid):
    agente_key = session.get("agente_key", "")
    # No se puede borrar si ya tiene canjes asociados — se perdería el
    # nombre/costo de esos canjes históricos. En ese caso, desactivarlo.
    rc = _req.get(
        f"{SUPABASE_URL}/rest/v1/canjes", headers=_supa_hdrs(),
        params={"beneficio_id": f"eq.{bid}", "select": "id", "limit": "1"}, timeout=10,
    )
    if rc.ok and rc.json():
        return {"error": "Ya tiene canjes asociados — desactivalo en vez de eliminarlo"}, 400
    r = _req.delete(
        f"{SUPABASE_URL}/rest/v1/beneficios", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{bid}", "agente": f"eq.{agente_key}"}, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


# ── Recomendaciones (carga manual del agente — Fase 1) ──────────────────

@app.route("/club/recomendaciones", methods=["GET"])
@login_required
def club_listar_recomendaciones():
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "*", "order": "fecha.desc"}, timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    recos = r.json()
    ids = sorted({x for rr in recos for x in (rr["contacto_que_recomienda_id"], rr["contacto_recomendado_id"])})
    nombres = {}
    if ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in ids)})", "select": "id,nombre"}, timeout=15,
        )
        if rc.ok:
            nombres = {c["id"]: c["nombre"] for c in rc.json()}
    for rr in recos:
        rr["_recomienda"] = nombres.get(rr["contacto_que_recomienda_id"])
        rr["_recomendado"] = nombres.get(rr["contacto_recomendado_id"])
    return {"recomendaciones": recos}


@app.route("/club/recomendaciones", methods=["POST"])
@login_required
def club_crear_recomendacion():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    recomienda_id = data.get("contacto_que_recomienda_id")
    recomendado_id = data.get("contacto_recomendado_id")
    if not recomienda_id or not recomendado_id:
        return {"error": "Faltan los dos contactos"}, 400
    if recomienda_id == recomendado_id:
        return {"error": "Un contacto no puede recomendarse a sí mismo"}, 400
    fila = {
        "contacto_que_recomienda_id": recomienda_id, "contacto_recomendado_id": recomendado_id,
        "agente": agente_key, "estado": "recibida", "origen": "carga_manual",
    }
    r = _req.post(f"{SUPABASE_URL}/rest/v1/recomendaciones", headers={**_supa_hdrs(), "Prefer": "return=representation"}, json=fila, timeout=10)
    if not r.ok:
        return {"error": r.text}, 500
    reco = r.json()[0]
    _club_registrar_movimiento(recomienda_id, agente_key, CLUB_PUNTOS_RECOMENDACION_RECIBIDA, "recomendacion_recibida", reco["id"])
    return {"ok": True, "recomendacion": reco}


@app.route("/club/recomendaciones/<int:rid>", methods=["PUT"])
@login_required
def club_editar_recomendacion(rid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    nuevo_estado = data.get("estado")
    if nuevo_estado not in CLUB_ESTADOS_RECOMENDACION:
        return {"error": "Estado inválido"}, 400
    rr = _req.get(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers=_supa_hdrs(),
        params={"id": f"eq.{rid}", "agente": f"eq.{agente_key}", "select": "*"}, timeout=10,
    )
    if not rr.ok or not rr.json():
        return {"error": "No encontrada"}, 404
    reco = rr.json()[0]
    _req.patch(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{rid}"}, json={"estado": nuevo_estado}, timeout=10,
    )
    quien = reco["contacto_que_recomienda_id"]
    # Las que vienen de la encuesta nacen "por validar" (validada=False) y no
    # suman nada — ni esto ni la "recibida" — hasta que el agente/operador
    # las valide (ver /club/recomendaciones/<id>/validar). Las cargadas a
    # mano por el agente ya nacen validadas, como antes.
    if not reco.get("validada", True):
        return {"ok": True, "sin_puntos": "todavía no está validada"}
    # Los puntos de "avanza" y "operación" se otorgan una sola vez cada uno,
    # sin importar cuántas veces cambie de estado entre medio (ej. de visita
    # a tasación sigue siendo "avanza", no suma dos veces).
    if nuevo_estado in CLUB_ESTADOS_AVANZA and not _club_ya_otorgado(rid, "recomendacion_avanza"):
        _club_registrar_movimiento(quien, agente_key, CLUB_PUNTOS_RECOMENDACION_AVANZA, "recomendacion_avanza", rid)
    elif nuevo_estado == "operacion" and not _club_ya_otorgado(rid, "recomendacion_operacion"):
        if not _club_ya_otorgado(rid, "recomendacion_avanza"):
            _club_registrar_movimiento(quien, agente_key, CLUB_PUNTOS_RECOMENDACION_AVANZA, "recomendacion_avanza", rid)
        _club_registrar_movimiento(quien, agente_key, CLUB_PUNTOS_RECOMENDACION_OPERACION, "recomendacion_operacion", rid)
    return {"ok": True}


@app.route("/club/recomendaciones/<int:rid>/validar", methods=["POST"])
@login_required
def club_validar_recomendacion(rid):
    agente_key = session.get("agente_key", "")
    rr = _req.get(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers=_supa_hdrs(),
        params={"id": f"eq.{rid}", "agente": f"eq.{agente_key}", "select": "*"}, timeout=10,
    )
    if not rr.ok or not rr.json():
        return {"error": "No encontrada"}, 404
    reco = rr.json()[0]
    if reco.get("validada"):
        return {"ok": True, "ya_validada": True}
    _req.patch(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{rid}"}, json={"validada": True}, timeout=10,
    )
    _club_registrar_movimiento(reco["contacto_que_recomienda_id"], agente_key, CLUB_PUNTOS_RECOMENDACION_RECIBIDA, "recomendacion_recibida", rid)
    return {"ok": True}


# ── Canjes (vista para el agente — la gestión completa es Fase 2) ───────

@app.route("/club/canjes", methods=["GET"])
@login_required
def club_listar_canjes():
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/canjes", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "*", "order": "fecha_pedido.desc"}, timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    canjes = r.json()
    cont_ids = sorted({c["contacto_id"] for c in canjes})
    ben_ids = sorted({c["beneficio_id"] for c in canjes})
    nombres, benef = {}, {}
    if cont_ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in cont_ids)})", "select": "id,nombre,telefono"}, timeout=15,
        )
        if rc.ok:
            nombres = {c["id"]: c for c in rc.json()}
    if ben_ids:
        rb = _req.get(
            f"{SUPABASE_URL}/rest/v1/beneficios", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in ben_ids)})", "select": "id,nombre,costo_puntos"}, timeout=15,
        )
        if rb.ok:
            benef = {b["id"]: b for b in rb.json()}
    for c in canjes:
        c["_contacto"] = nombres.get(c["contacto_id"])
        c["_beneficio"] = benef.get(c["beneficio_id"])
    return {"canjes": canjes}


# ── Resumen de respuestas de la encuesta mensual ─────────────────────────
# El objetivo real de la encuesta no es la respuesta en sí, sino el
# referido que puede salir de ella — por eso esta vista ordena primero a
# quienes dieron una señal fuerte (piensan mudarse / conocen a alguien)
# pero todavía NO dejaron un referido, para que el agente los llame.

@app.route("/club/respuestas", methods=["GET"])
@login_required
def club_respuestas():
    agente_key = session.get("agente_key", "")
    rresp = _req.get(
        f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "*", "order": "created_at.desc"}, timeout=15,
    )
    if not rresp.ok:
        return {"error": rresp.text}, 500
    filas = rresp.json()
    if not filas:
        return {"respuestas": []}

    cont_ids = list({f["contacto_id"] for f in filas})
    rc = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"id": f"in.({','.join(str(i) for i in cont_ids)})", "select": "id,nombre,telefono,club_activo"}, timeout=15,
    )
    nombres = {c["id"]: c for c in (rc.json() if rc.ok else [])}
    # si el contacto ya no está activo en el Club (por ej. de prueba y luego
    # desactivado), su respuesta histórica no tiene sentido mostrarla acá.
    filas = [f for f in filas if nombres.get(f["contacto_id"], {}).get("club_activo")]
    if not filas:
        return {"respuestas": []}

    def peso(f):
        r = f.get("respuestas") or {}
        tiene_referido = bool(f.get("recomienda_a"))
        senal = 2 if r.get("mudanza") == "si" else 1 if r.get("mudanza") in ("tal_vez",) or r.get("conoce") == "si" else 0
        # señal fuerte y SIN referido va primero; con referido ya dado, al final.
        return (0 if (senal > 0 and not tiene_referido) else 1, -senal, tiene_referido)

    out = []
    for f in filas:
        c = nombres.get(f["contacto_id"], {})
        r = f.get("respuestas") or {}
        out.append({
            "contacto_id": f["contacto_id"], "nombre": c.get("nombre") or "—", "telefono": c.get("telefono") or "",
            "periodo": f.get("periodo"), "fecha": f.get("created_at"),
            "atencion": r.get("atencion"), "mudanza": r.get("mudanza"), "conoce": r.get("conoce"),
            "recomienda_a": f.get("recomienda_a"),
        })
    out.sort(key=lambda o: peso({"respuestas": {"mudanza": o["mudanza"], "conoce": o["conoce"]}, "recomienda_a": o["recomienda_a"]}))
    return {"respuestas": out}


# ── Envío mensual asistido por WhatsApp ──────────────────────────────────

@app.route("/club/envio_mes", methods=["GET"])
@login_required
def club_envio_mes():
    agente_key = session.get("agente_key", "")
    periodo = datetime.date.today().strftime("%Y-%m")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "club_activo": "eq.true", "select": "id,nombre,telefono,club_token", "order": "nombre.asc"}, timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    contactos = r.json()

    renv = _req.get(
        f"{SUPABASE_URL}/rest/v1/club_envios_mes", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "periodo": f"eq.{periodo}", "select": "contacto_id,fecha_envio"}, timeout=15,
    )
    enviados = {e["contacto_id"]: e["fecha_envio"] for e in (renv.json() if renv.ok else [])}

    rresp = _req.get(
        f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "periodo": f"eq.{periodo}", "select": "contacto_id"}, timeout=15,
    )
    respondieron = {x["contacto_id"] for x in (rresp.json() if rresp.ok else [])}

    saldos = {}
    ids = [c["id"] for c in contactos]
    if ids:
        rsaldo = _req.get(
            f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
            params={"contacto_id": f"in.({','.join(str(i) for i in ids)})", "select": "contacto_id,puntos"}, timeout=15,
        )
        for m in (rsaldo.json() if rsaldo.ok else []):
            saldos[m["contacto_id"]] = saldos.get(m["contacto_id"], 0) + m["puntos"]

    agente_info = obtener_agentes().get(agente_key, {})
    nombre_club = agente_info.get("club_nombre") or "Club de referidos"
    plantilla = agente_info.get("club_mensaje_envio")
    tiene_video = bool(agente_info.get("club_video_url"))
    plantilla_video = agente_info.get("club_mensaje_video") or "Hola {nombre}! Mirá esto, te juro que está genial 😄\n\n{link}"
    base_url = request.url_root.rstrip("/")
    # En modo operador, el mensaje se presenta en tercera persona — lo manda
    # otra persona del equipo, no el agente (spec sección 6).
    operando_como = agente_info.get("nombre") if session.get("operador_real_key") else None
    for c in contactos:
        c["enviado"] = c["id"] in enviados
        c["fecha_envio"] = enviados.get(c["id"])
        c["respondio"] = c["id"] in respondieron
        nombre_primero = (c.get("nombre") or "").split(" ")[0] or "vos"
        c["link"] = f"{base_url}/club/{c['club_token']}"
        if tiene_video:
            link_video = f"{base_url}/club/{agente_key}/video?c={c['club_token']}"
            cuerpo_video = plantilla_video.replace("{nombre}", nombre_primero).replace("{link}", link_video)
            c["mensajeVideo"] = f"Te escribo de parte de {operando_como}: {cuerpo_video}" if operando_como else cuerpo_video
        puntos = saldos.get(c["id"], 0)
        if plantilla:
            cuerpo = (
                plantilla.replace("{nombre}", nombre_primero).replace("{puntos}", str(puntos))
                .replace("{club}", nombre_club).replace("{link}", c["link"])
            )
            c["mensaje"] = f"Te escribo de parte de {operando_como}: {cuerpo}" if operando_como else cuerpo
        else:
            intro = f"¡Hola, {nombre_primero}! Te escribo de parte de {operando_como}:" if operando_como else f"¡Hola, {nombre_primero}!"
            c["mensaje"] = (
                f"{intro} este diciembre el {nombre_club} entrega regalos antes de las Fiestas 🎄 "
                f"Ya tenés {puntos} puntos, y los podés cambiar por premios. Cupos limitados, hasta el 22/12. "
                f"Entrá acá 👉 {c['link']}"
            )

    vistos_video = 0
    if tiene_video and ids:
        rv = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in ids)})", "club_video_visto_en": "not.is.null", "select": "id"}, timeout=15,
        )
        vistos_video = len(rv.json()) if rv.ok else 0

    return {"contactos": contactos, "periodo": periodo, "tieneVideo": tiene_video, "vistosVideo": vistos_video}


@app.route("/club/envio_mes/<int:cid>/marcar", methods=["POST"])
@login_required
def club_marcar_enviado(cid):
    agente_key = session.get("agente_key", "")
    periodo = datetime.date.today().strftime("%Y-%m")
    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/club_envios_mes",
        headers={**_supa_hdrs(), "Prefer": "resolution=merge-duplicates,return=minimal"},
        params={"on_conflict": "contacto_id,periodo"},
        json={"contacto_id": cid, "agente": agente_key, "periodo": periodo}, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


# ── Página pública del contacto (sin login) ──────────────────────────────

@app.route("/club/<token>")
def club_pagina_publica(token):
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"club_token": f"eq.{token}", "select": "*"}, timeout=10,
    )
    contacto = (r.json() or [None])[0] if r.ok else None
    if not contacto or not contacto.get("club_activo"):
        return render_template("club_no_encontrado.html"), 404

    agente_key = contacto["agente"]
    agente = obtener_agentes().get(agente_key, {})
    color = agente.get("club_color_primario") or "#E0633A"
    acc2 = _club_soft_tint(color)
    acc_dark = _club_lighten_hex(color, 0.70)
    acc2_dark = _club_lighten_hex(color, 0.16, saturacion_min=0.30)

    saldo = _club_saldo(contacto["id"])

    hoy = datetime.date.today()
    inicio_mes = hoy.replace(day=1).isoformat()
    rm = _req.get(
        f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
        params={"contacto_id": f"eq.{contacto['id']}", "fecha": f"gte.{inicio_mes}", "select": "puntos"}, timeout=10,
    )
    sumados_mes = sum(f["puntos"] for f in rm.json()) if rm.ok else 0

    rr = _req.get(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers=_supa_hdrs(),
        params={"contacto_que_recomienda_id": f"eq.{contacto['id']}", "select": "*", "order": "fecha.desc"}, timeout=10,
    )
    recos_raw = rr.json() if rr.ok else []
    recom_ids = [x["id"] for x in recos_raw]
    puntos_por_reco = {}
    if recom_ids:
        rmv = _req.get(
            f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
            params={
                "referencia_id": f"in.({','.join(str(i) for i in recom_ids)})",
                "motivo": "in.(recomendacion_recibida,recomendacion_avanza,recomendacion_operacion)",
                "select": "referencia_id,puntos",
            }, timeout=10,
        )
        if rmv.ok:
            for f in rmv.json():
                puntos_por_reco[f["referencia_id"]] = puntos_por_reco.get(f["referencia_id"], 0) + f["puntos"]
    rec_contacto_ids = [x["contacto_recomendado_id"] for x in recos_raw]
    nombres_recomendados = {}
    if rec_contacto_ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in rec_contacto_ids)})", "select": "id,nombre"}, timeout=10,
        )
        if rc.ok:
            nombres_recomendados = {c["id"]: c["nombre"] for c in rc.json()}

    recomendaciones = []
    for x in recos_raw:
        nombre_completo = nombres_recomendados.get(x["contacto_recomendado_id"]) or "Alguien"
        partes = nombre_completo.split(" ")
        # Privacidad (spec 4 y 9): solo nombre de pila + inicial del apellido.
        nombre_mostrado = partes[0] + (f" {partes[1][0]}." if len(partes) > 1 and partes[1] else "")
        recomendaciones.append({
            "fecha": (x.get("fecha") or "")[:10],
            "nombre": nombre_mostrado,
            "estado": CLUB_ESTADO_LABEL.get(x["estado"], x["estado"]),
            "puntos": puntos_por_reco.get(x["id"], 0),
        })

    rb = _req.get(
        f"{SUPABASE_URL}/rest/v1/beneficios", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "activo": "eq.true", "select": "*", "order": "costo_puntos.asc"}, timeout=10,
    )
    beneficios = [{"id": b["id"], "nombre": b["nombre"], "costo": b["costo_puntos"]} for b in (rb.json() if rb.ok else [])]

    periodo_actual = hoy.strftime("%Y-%m")
    rre = _req.get(
        f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers=_supa_hdrs(),
        params={"contacto_id": f"eq.{contacto['id']}", "periodo": f"eq.{periodo_actual}", "select": "id", "limit": "1"}, timeout=10,
    )
    ya_respondio = bool(rre.ok and rre.json())

    digits_agente = re.sub(r"\D", "", agente.get("club_telefono") or "")

    datos = {
        "agente": agente.get("nombre") or agente_key,
        "agenteCorto": (agente.get("nombre") or agente_key).split(" ")[0],
        "nombreClub": agente.get("club_nombre") or None,
        "cargo": agente.get("oficina") or "",
        "contactoAgente": agente.get("club_telefono") or agente.get("email") or "",
        "whatsapp": ("549" + digits_agente) if digits_agente else "",
        "contacto": (contacto.get("nombre") or "").split(" ")[0] or "vos",
        "periodo": f"{CLUB_MESES[hoy.month - 1].capitalize()} de {hoy.year}",
        "saldo": saldo,
        "sumados": sumados_mes,
        "recomendaciones": recomendaciones,
        "beneficios": beneficios,
        "yaRespondio": ya_respondio,
        "videoUrl": agente.get("club_video_url") or None,
        "videoPoster": agente.get("club_video_poster_url") or None,
    }
    return render_template(
        "club_publico.html", datos_json=json.dumps(datos, ensure_ascii=False), token=token,
        color=color, acc2=acc2, acc_dark=acc_dark, acc2_dark=acc2_dark,
    )


def _club_guardar_respuesta_encuesta(contacto, atencion, mudanza, conoce, referido_nombre, referido_telefono, referido_email, origen="encuesta"):
    """Guarda una respuesta de encuesta y otorga los puntos correspondientes.
    Compartida entre el formulario público (el contacto responde solo) y la
    carga manual (el agente anota lo que le contestaron por WhatsApp)."""
    # Para que cuente como referido hace falta un dato de contacto real —
    # un nombre solo no alcanza (no se puede validar ni contactar a nadie).
    # El frontend ya exige esto antes de habilitar "Enviar", esto es el
    # respaldo del lado del servidor.
    if referido_nombre and not (referido_telefono or referido_email):
        referido_nombre = None

    # Freno anti-doble-click (no "anti reintento legítimo"): la spec pide
    # "un límite de envíos para evitar abusos", pero el criterio 3 exige que
    # una segunda respuesta REAL en el mismo mes se guarde igual (solo sin
    # puntos) — por eso esto es corto, solo para el doble-tap accidental,
    # no para bloquear un reenvío a los pocos minutos.
    rprev = _req.get(
        f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers=_supa_hdrs(),
        params={"contacto_id": f"eq.{contacto['id']}", "select": "created_at", "order": "created_at.desc", "limit": "1"}, timeout=10,
    )
    if rprev.ok and rprev.json():
        try:
            dt = datetime.datetime.fromisoformat(rprev.json()[0]["created_at"].replace("Z", "+00:00"))
            if (datetime.datetime.now(datetime.timezone.utc) - dt).total_seconds() < 3:
                return {"error": "Ya se registró tu respuesta — esperá unos segundos."}, 429
        except Exception:
            pass

    periodo = datetime.date.today().strftime("%Y-%m")
    rmes = _req.get(
        f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers=_supa_hdrs(),
        params={"contacto_id": f"eq.{contacto['id']}", "periodo": f"eq.{periodo}", "select": "id", "limit": "1"}, timeout=10,
    )
    ya_este_mes = bool(rmes.ok and rmes.json())

    bonus_referido = 0
    if referido_nombre and not ya_este_mes:
        if referido_telefono:
            bonus_referido += CLUB_PUNTOS_REFERIDO_TELEFONO
        if referido_email:
            bonus_referido += CLUB_PUNTOS_REFERIDO_EMAIL

    puntos_encuesta = 0 if ya_este_mes else CLUB_PUNTOS_ENCUESTA
    puntos = puntos_encuesta + bonus_referido

    fila = {
        "contacto_id": contacto["id"], "agente": contacto["agente"], "periodo": periodo,
        "respuestas": {
            "atencion": atencion, "mudanza": mudanza, "conoce": conoce,
            "referido_telefono": referido_telefono, "referido_email": referido_email,
        },
        "recomienda_a": referido_nombre, "puntos_otorgados": puntos,
    }
    rins = _req.post(f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers={**_supa_hdrs(), "Prefer": "return=representation"}, json=fila, timeout=10)
    if not rins.ok:
        return {"error": rins.text}, 500
    respuesta = rins.json()[0]
    if puntos_encuesta:
        _club_registrar_movimiento(contacto["id"], contacto["agente"], puntos_encuesta, "encuesta", respuesta["id"])
    if bonus_referido:
        _club_registrar_movimiento(contacto["id"], contacto["agente"], bonus_referido, "encuesta_bonus_referido", respuesta["id"])

    # Referido con dato de contacto real -> se crea (o vincula) el contacto y
    # la Recomendación queda cargada "por validar". No suma los puntos de
    # "recibida" todavía — eso pasa recién cuando el agente/operador valida
    # (ver /club/recomendaciones/<id>/validar) — y nunca se le avisa nada a
    # la persona recomendada, solo queda anotada para que el agente la llame.
    if referido_nombre and not ya_este_mes:
        recomendado_id = _club_vincular_o_crear_contacto_referido(contacto["agente"], referido_nombre, referido_telefono, referido_email)
        if recomendado_id and recomendado_id != contacto["id"]:
            _req.post(
                f"{SUPABASE_URL}/rest/v1/recomendaciones", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
                json={
                    "contacto_que_recomienda_id": contacto["id"], "contacto_recomendado_id": recomendado_id,
                    "agente": contacto["agente"], "estado": "recibida", "origen": origen, "validada": False,
                }, timeout=10,
            )

    return {"ok": True, "puntos_otorgados": puntos, "ya_habia_respondido": ya_este_mes}


@app.route("/club/<token>/encuesta", methods=["POST"])
def club_enviar_encuesta(token):
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"club_token": f"eq.{token}", "select": "id,agente,club_activo"}, timeout=10,
    )
    contacto = (r.json() or [None])[0] if r.ok else None
    if not contacto or not contacto.get("club_activo"):
        return {"error": "No encontrado"}, 404

    data = request.get_json(silent=True) or {}
    atencion = data.get("atencion")
    mudanza = data.get("mudanza")
    conoce = data.get("conoce")
    referido_nombre = (data.get("referido_nombre") or "").strip() or None
    referido_telefono = (data.get("referido_telefono") or "").strip() or None
    referido_email = (data.get("referido_email") or "").strip() or None
    if atencion not in (1, 2, 3, 4, 5) or mudanza not in ("si", "tal_vez", "no") or conoce not in ("si", "no"):
        return {"error": "Respuestas inválidas"}, 400
    return _club_guardar_respuesta_encuesta(contacto, atencion, mudanza, conoce, referido_nombre, referido_telefono, referido_email, origen="encuesta")


@app.route("/club/contactos/<int:cid>/respuesta_manual", methods=["POST"])
@login_required
def club_respuesta_manual(cid):
    """Carga lo que el contacto contestó por WhatsApp (sin pasar por el
    link). Si todavía no estaba en el Club, lo inscribe de paso — no tiene
    sentido pedirle que conteste y después no poder darle los puntos."""
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}", "select": "id,agente,club_activo,club_token,etapa"}, timeout=10,
    )
    contacto = (r.json() or [None])[0] if r.ok else None
    if not contacto:
        return {"error": "No encontrado"}, 404

    data = request.get_json(silent=True) or {}
    mudanza = data.get("mudanza")
    referido_nombre = (data.get("referido_nombre") or "").strip() or None
    referido_telefono = (data.get("referido_telefono") or "").strip() or None
    referido_email = (data.get("referido_email") or "").strip() or None
    if mudanza not in ("si", "tal_vez", "no"):
        return {"error": "Respuesta inválida"}, 400
    conoce = "si" if referido_nombre else "no"

    if not contacto.get("club_activo"):
        token = contacto.get("club_token") or _club_generar_token()
        _req.patch(
            f"{SUPABASE_URL}/rest/v1/contactos", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            params={"id": f"eq.{cid}"},
            json={"club_activo": True, "club_fecha_alta": datetime.datetime.now().isoformat(), "club_token": token},
            timeout=10,
        )
        rb = _req.get(
            f"{SUPABASE_URL}/rest/v1/movimientos_puntos", headers=_supa_hdrs(),
            params={"contacto_id": f"eq.{cid}", "motivo": "eq.bienvenida_club", "select": "id", "limit": "1"}, timeout=10,
        )
        if not (rb.ok and rb.json()):
            _club_registrar_movimiento(cid, agente_key, CLUB_PUNTOS_BIENVENIDA, "bienvenida_club")

    resultado = _club_guardar_respuesta_encuesta(contacto, None, mudanza, conoce, referido_nombre, referido_telefono, referido_email, origen="manual")
    if isinstance(resultado, tuple):
        return resultado

    quiere_operar = mudanza in ("si", "tal_vez")
    if quiere_operar and (contacto.get("etapa") or "").lower() != "caliente":
        _req.patch(
            f"{SUPABASE_URL}/rest/v1/contactos", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            params={"id": f"eq.{cid}"}, json={"etapa": "Caliente"}, timeout=10,
        )
    resultado["quiere_operar"] = quiere_operar
    return resultado


@app.route("/club/<token>/canjear", methods=["POST"])
def club_canjear(token):
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"club_token": f"eq.{token}", "select": "id,agente,club_activo"}, timeout=10,
    )
    contacto = (r.json() or [None])[0] if r.ok else None
    if not contacto or not contacto.get("club_activo"):
        return {"error": "No encontrado"}, 404

    data = request.get_json(silent=True) or {}
    beneficio_id = data.get("beneficio_id")
    if not beneficio_id:
        return {"error": "Falta el beneficio"}, 400
    rb = _req.get(
        f"{SUPABASE_URL}/rest/v1/beneficios", headers=_supa_hdrs(),
        params={"id": f"eq.{beneficio_id}", "agente": f"eq.{contacto['agente']}", "activo": "eq.true", "select": "*"}, timeout=10,
    )
    beneficio = (rb.json() or [None])[0] if rb.ok else None
    if not beneficio:
        return {"error": "Ese beneficio ya no está disponible"}, 404
    if _club_saldo(contacto["id"]) < beneficio["costo_puntos"]:
        return {"error": "Todavía no te alcanzan los puntos"}, 400

    rc = _req.post(
        f"{SUPABASE_URL}/rest/v1/canjes", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        json={"contacto_id": contacto["id"], "beneficio_id": beneficio_id, "agente": contacto["agente"], "estado": "pedido"}, timeout=10,
    )
    if not rc.ok:
        return {"error": rc.text}, 500
    return {"ok": True}


@app.route("/club/<token>/baja", methods=["POST"])
def club_baja(token):
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/contactos", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"club_token": f"eq.{token}"}, json={"club_activo": False}, timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


@app.route("/club/<token>/video_evento", methods=["POST"])
def club_video_evento(token):
    data = request.get_json(silent=True) or {}
    if data.get("accion") != "play":
        return {"ok": True}  # solo "play" cuenta como "vio el video" — abrir la página sola no se registra
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"club_token": f"eq.{token}", "select": "id,club_video_visto_en"}, timeout=10,
    )
    contacto = (r.json() or [None])[0] if r.ok else None
    if not contacto:
        return {"error": "No encontrado"}, 404
    if not contacto.get("club_video_visto_en"):
        _req.patch(
            f"{SUPABASE_URL}/rest/v1/contactos", headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            params={"id": f"eq.{contacto['id']}"},
            json={"club_video_visto_en": datetime.datetime.now(datetime.timezone.utc).isoformat()}, timeout=10,
        )
    return {"ok": True}


@app.route("/club/<agente_key>/video")
def club_video_publico(agente_key):
    agente = obtener_agentes().get(agente_key)
    if not agente or not agente.get("club_video_url"):
        return render_template("club_no_encontrado.html"), 404
    digits_agente = re.sub(r"\D", "", agente.get("club_telefono") or "")
    nombre_agente = agente.get("nombre") or agente_key
    base_url = request.url_root.rstrip("/")
    poster_url = agente.get("club_video_poster_url") or ""
    return render_template(
        "club_video_publico.html",
        nombre_agente=nombre_agente,
        video_url=agente.get("club_video_url"),
        poster_url=poster_url,
        poster_absoluta=(base_url + poster_url) if poster_url else "",
        whatsapp=("549" + digits_agente) if digits_agente else "",
        og_titulo=agente.get("club_video_titulo") or f"Un video para vos · {nombre_agente}",
        og_descripcion=agente.get("club_video_descripcion") or "Mirá este video y escribime si te interesa.",
        token=request.args.get("c", ""),
    )


# ══════════════════════════════════════════════════════════════════════
#  MODO OPERADOR
# ══════════════════════════════════════════════════════════════════════
# Mientras se opera, session["agente_key"] pasa a ser el del agente
# OPERADO — así todas las rutas que ya existen (Club, Dueño Vende, Visitas,
# Campañas, etc.) siguen funcionando sin tocarlas. La identidad real queda
# guardada aparte en session["operador_real_key"] para la franja de arriba
# y para poder volver. Nunca se confía en lo que mande el cliente: los
# permisos (es_operador / acepta_operador) se revalidan acá adentro contra
# la base cada vez.

@app.route("/operador/estado", methods=["GET"])
@login_required
def operador_estado():
    real_key = session.get("operador_real_key")
    if real_key:
        ag_operado = obtener_agentes().get(session.get("agente_key", ""), {})
        ag_real = obtener_agentes().get(real_key, {})
        return {
            "operando": True,
            "agente_operado": ag_operado.get("nombre") or session.get("agente_key"),
            "operador_nombre": ag_real.get("nombre") or real_key,
            "puede_operar": bool(ag_real.get("es_operador")),
        }
    ag = obtener_agentes().get(session.get("agente_key", ""), {})
    opciones = []
    if ag.get("es_operador"):
        opciones = [
            {"key": k, "nombre": v.get("nombre") or k}
            for k, v in obtener_agentes(forzar=True).items()
            if v.get("acepta_operador") and k != session.get("agente_key")
        ]
    return {"operando": False, "puede_operar": bool(ag.get("es_operador")), "opciones": opciones}


@app.route("/operador/entrar", methods=["POST"])
@login_required
def operador_entrar():
    if session.get("operador_real_key"):
        return {"error": "Ya estás operando — salí primero para cambiar de agente."}, 400
    data = request.get_json(silent=True) or {}
    destino = (data.get("agente_key") or "").strip()
    agentes = obtener_agentes(forzar=True)  # fresco: no confiar en cache para un chequeo de permisos
    yo = agentes.get(session.get("agente_key", ""), {})
    if not yo.get("es_operador"):
        return {"error": "No tenés permiso para operar por otros agentes"}, 403
    destino_ag = agentes.get(destino)
    if not destino_ag or not destino_ag.get("acepta_operador"):
        return {"error": "Ese agente no está habilitado para que operen por él"}, 403

    real_key = session["agente_key"]
    session["operador_real_key"] = real_key
    session["agente_key"] = destino
    print(f"[operador] INICIO · {real_key} empieza a operar por {destino} · {datetime.datetime.now().isoformat()}")
    return {"ok": True, "agente_operado": destino_ag.get("nombre") or destino}


@app.route("/operador/salir", methods=["POST"])
@login_required
def operador_salir():
    real_key = session.get("operador_real_key")
    if not real_key:
        return {"error": "No estás operando por nadie"}, 400
    operado_key = session.get("agente_key", "")
    session["agente_key"] = real_key
    session.pop("operador_real_key", None)
    print(f"[operador] FIN · {real_key} termina de operar por {operado_key} · {datetime.datetime.now().isoformat()}")
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════
#  "HOY" MÍNIMA — solo las 4 tareas pedidas (sección 4 de la spec de UX)
# ══════════════════════════════════════════════════════════════════════

@app.route("/hoy/tareas", methods=["GET"])
@login_required
def hoy_tareas():
    agente_key = session.get("agente_key", "")

    # 1. Contactos que piensan mudarse (respondieron "sí" o "tal vez" en la
    # encuesta del club en algún momento — se queda con la más reciente de
    # cada contacto, no duplica si respondió varias veces).
    rmud = _req.get(
        f"{SUPABASE_URL}/rest/v1/respuestas_encuesta", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "contacto_id,respuestas,fecha", "order": "fecha.desc"}, timeout=15,
    )
    vistos, mudanza_ids = set(), []
    for r in (rmud.json() if rmud.ok else []):
        cid = r["contacto_id"]
        if cid in vistos:
            continue
        vistos.add(cid)
        if (r.get("respuestas") or {}).get("mudanza") in ("si", "tal_vez"):
            mudanza_ids.append(cid)
    mudanza = []
    if mudanza_ids:
        rc = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in mudanza_ids)})", "select": "id,nombre,telefono"}, timeout=15,
        )
        mudanza = rc.json() if rc.ok else []

    # 2. Recomendaciones por validar
    rrec = _req.get(
        f"{SUPABASE_URL}/rest/v1/recomendaciones", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "validada": "eq.false", "select": "*", "order": "fecha.desc"}, timeout=15,
    )
    recos = rrec.json() if rrec.ok else []
    ids_reco = sorted({x for r_ in recos for x in (r_["contacto_que_recomienda_id"], r_["contacto_recomendado_id"])})
    nombres_reco = {}
    if ids_reco:
        rc2 = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in ids_reco)})", "select": "id,nombre"}, timeout=15,
        )
        if rc2.ok:
            nombres_reco = {c["id"]: c["nombre"] for c in rc2.json()}
    for r_ in recos:
        r_["_recomienda"] = nombres_reco.get(r_["contacto_que_recomienda_id"])
        r_["_recomendado"] = nombres_reco.get(r_["contacto_recomendado_id"])

    # 3. Canjes por entregar
    rcanj = _req.get(
        f"{SUPABASE_URL}/rest/v1/canjes", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "estado": "eq.pedido", "select": "*", "order": "fecha_pedido.desc"}, timeout=15,
    )
    canjes = rcanj.json() if rcanj.ok else []
    ids_cont = sorted({c["contacto_id"] for c in canjes})
    ids_ben = sorted({c["beneficio_id"] for c in canjes})
    cont_por_id, nombres_ben = {}, {}
    if ids_cont:
        rc3 = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in ids_cont)})", "select": "id,nombre,telefono"}, timeout=15,
        )
        if rc3.ok:
            cont_por_id = {c["id"]: c for c in rc3.json()}
    if ids_ben:
        rb = _req.get(
            f"{SUPABASE_URL}/rest/v1/beneficios", headers=_supa_hdrs(),
            params={"id": f"in.({','.join(str(i) for i in ids_ben)})", "select": "id,nombre"}, timeout=15,
        )
        if rb.ok:
            nombres_ben = {b["id"]: b["nombre"] for b in rb.json()}
    for c in canjes:
        cont = cont_por_id.get(c["contacto_id"]) or {}
        c["_contacto"] = cont.get("nombre")
        c["_contacto_telefono"] = cont.get("telefono")
        c["_beneficio"] = nombres_ben.get(c["beneficio_id"])

    # 4. Envíos del mes pendientes
    periodo = datetime.date.today().strftime("%Y-%m")
    ract = _req.get(
        f"{SUPABASE_URL}/rest/v1/contactos", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "club_activo": "eq.true", "select": "id,nombre,telefono,club_token"}, timeout=15,
    )
    activos = ract.json() if ract.ok else []
    renv = _req.get(
        f"{SUPABASE_URL}/rest/v1/club_envios_mes", headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "periodo": f"eq.{periodo}", "select": "contacto_id"}, timeout=15,
    )
    enviados_ids = {e["contacto_id"] for e in (renv.json() if renv.ok else [])}
    pendientes_envio = [c for c in activos if c["id"] not in enviados_ids]
    base_url = request.url_root.rstrip("/")
    operando_como = obtener_agentes().get(agente_key, {}).get("nombre") if session.get("operador_real_key") else None
    for c in pendientes_envio:
        nombre_primero = (c.get("nombre") or "").split(" ")[0] or "vos"
        c["link"] = f"{base_url}/club/{c['club_token']}"
        intro = f"¡Hola, {nombre_primero}! Te escribo de parte de {operando_como}:" if operando_como else f"¡Hola, {nombre_primero}!"
        c["mensaje"] = f"{intro} Te dejo tu estado de cuenta del Club de referidos: tus puntos, tus recomendaciones y lo que podés canjear 👉 {c['link']}. Si respondés la encuesta, sumás 150 puntos más."

    return {
        "mudanza": mudanza,
        "recomendaciones_por_validar": recos,
        "canjes_por_entregar": canjes,
        "envios_pendientes": pendientes_envio,
    }


_SUPA_INJECT = r"""
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400;500;600;700;800&family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,700;12..96,800&family=Hanken+Grotesque:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
/* ================================================================
   AURORA CRM OVERRIDE  —  injected into legacy McKinsey CRM HTML
   bg #FBF6F0 · white #ffffff · accent #E0633A · ink #2A2530
   ================================================================ */

/* ── Global tokens ── */
:root {
  --mp-paper:  #FBF6F0 !important;
  --mp-ink:    #2A2530 !important;
  --mp-ink2:   #4A3F38 !important;
  --mp-rule:   #EBE2D6 !important;
  --mp-mute:   #8C8475 !important;
  --mp-mute2:  #B6AE9F !important;
  --mp-accent: #E0633A !important;
  --mp-gold:   #D9912F !important;
  --mp-serif:  "Hanken Grotesque",system-ui,sans-serif !important;
  --mp-sans:   "Hanken Grotesque",system-ui,sans-serif !important;
  --mp-mono:   "Hanken Grotesque",system-ui,sans-serif !important;
  --bg:#FBF6F0 !important; --sf:#ffffff !important; --sf2:#F6EFE7 !important;
  --br:#EBE2D6 !important; --tx:#2A2530 !important;
  --mu:#8C8475 !important; --mu2:#B6AE9F !important;
  --ac:#E0633A !important; --ach:#C84E28 !important; --acl:rgba(224,99,58,.07) !important;
  --navy:#2A2530 !important; --navy2:#1C1410 !important;
  --navybr:#EBE2D6 !important;
  --agent-dot:#E0633A !important; --agent-solid:#E0633A !important;
}
body { font-family:"Hanken Grotesque",system-ui,sans-serif !important; background:#FBF6F0 !important; }

/* ── Topbar ── */
.topbar { background:#ffffff !important; border-bottom:1px solid #EBE2D6 !important; }
.topbar-logo,.topbar-logo .logo-m90 { color:#2A2530 !important; }
.topbar-logo .logo-traccion { color:#E0633A !important; font-family:"Hanken Grotesque",sans-serif !important; letter-spacing:0 !important; }
.topbar-agent { color:#8C8475 !important; font-family:"Hanken Grotesque",sans-serif !important; letter-spacing:0 !important; }
.topbar-sep { background:#EBE2D6 !important; }
.sync-badge { color:#8C8475 !important; font-family:"Hanken Grotesque",sans-serif !important; letter-spacing:0 !important; }
.sync-dot { background:#E0633A !important; }
.sync-dot.loading { background:#D9912F !important; }
.sync-dot.error   { background:#DB5337 !important; }
.topbar-search {
  background:#FBF6F0 !important; border:1px solid #EBE2D6 !important; border-radius:8px !important;
}
.topbar-search input { color:#2A2530 !important; font-family:"Hanken Grotesque",sans-serif !important; }
.topbar-search input::placeholder { color:#B6AE9F !important; }
.topbar-search svg { color:#8C8475 !important; opacity:1 !important; }
.topbar-search:focus-within { border-color:#E0633A !important; box-shadow:0 0 0 3px #FBEAE2 !important; }
.shortcut { color:#8C8475 !important; background:#FBF6F0 !important; border-color:#EBE2D6 !important; border-radius:4px !important; }
.btn-topbar {
  background:#FBF6F0 !important; border:1px solid #EBE2D6 !important; color:#4A3F38 !important;
  font-family:"Hanken Grotesque",sans-serif !important; text-transform:none !important;
  letter-spacing:0 !important; font-size:.78rem !important; border-radius:7px !important;
}
.btn-topbar:hover { background:#FBEAE2 !important; border-color:#E0633A !important; color:#C84E28 !important; }
.daily-badge { background:#FBF6F0 !important; border-color:#EBE2D6 !important; color:#4A3F38 !important; border-radius:7px !important; }
.daily-badge:hover { background:#FBEAE2 !important; }
.btn-resumen { display:none !important; }

/* ── Sidebar ── */
.sidebar { background:#ffffff !important; border-right:1px solid #EBE2D6 !important; }
.sidebar::-webkit-scrollbar-thumb { background:#EBE2D6 !important; }
.nav-section-label { color:#B6AE9F !important; font-family:"Hanken Grotesque",sans-serif !important; letter-spacing:0 !important; font-size:.63rem !important; font-weight:600 !important; }
.nav-item { color:#4A3F38 !important; border-left-color:transparent !important; font-family:"Hanken Grotesque",sans-serif !important; text-transform:none !important; letter-spacing:0 !important; }
.nav-item:hover { background:#F6EFE7 !important; color:#2A2530 !important; }
.nav-item.active { background:#FBEAE2 !important; border-left-color:#E0633A !important; color:#C84E28 !important; font-weight:600 !important; }
.nav-badge { background:#F6EFE7 !important; color:#B6AE9F !important; border-radius:999px !important; }
.nav-item.active .nav-badge { background:#FBEAE2 !important; color:#E0633A !important; font-weight:600 !important; }
.kpi-label { color:#8C8475 !important; font-family:"Hanken Grotesque",sans-serif !important; }
.kpi-num { color:#2A2530 !important; }
.kpi-item { border-left-color:transparent !important; }
.kpi-item:hover { background:#F6EFE7 !important; }
.kpi-item.active { background:#FBEAE2 !important; border-left-color:#E0633A !important; }
.kpi-item.kr .kpi-num { color:#DB5337 !important; }
.kpi-item.ko .kpi-num { color:#D9912F !important; }
.kpi-item.ky .kpi-num { color:#b07815 !important; }
.kpi-item.kg .kpi-num { color:#E0633A !important; }
.fb { color:#4A3F38 !important; border-left-color:transparent !important; font-family:"Hanken Grotesque",sans-serif !important; text-transform:none !important; letter-spacing:0 !important; }
.fb:hover { background:#F6EFE7 !important; color:#2A2530 !important; }
.fb.on { background:#FBEAE2 !important; border-left-color:#E0633A !important; color:#C84E28 !important; font-weight:600 !important; }
.fb .cnt { background:#F6EFE7 !important; color:#B6AE9F !important; border-radius:999px !important; }
.fb.on .cnt { background:#FBEAE2 !important; color:#E0633A !important; }
.sidebar-stats { border-top:1px solid #EBE2D6 !important; }
.sstat { color:#B6AE9F !important; font-family:"Hanken Grotesque",sans-serif !important; }
.sstat span { color:#4A3F38 !important; }
.btn-reset { background:#FBF6F0 !important; border:1px solid #EBE2D6 !important; color:#8C8475 !important; font-family:"Hanken Grotesque",sans-serif !important; font-size:.74rem !important; border-radius:6px !important; padding:5px 12px !important; }
.btn-reset:hover { background:#FBEAE2 !important; color:#C84E28 !important; }

/* ── Main ── */
.main-content,.view-container,main,.main { background:#FBF6F0 !important; }

/* ── Aurora greeting header (compacto) ── */
#aurora-greet { flex-shrink:0; padding:10px 20px 8px !important; }

/* ── Stats Row → Aurora KPI cards (inline compacto) ── */
.stats-row {
  display:flex !important; flex-wrap:nowrap !important; gap:8px !important;
  padding:10px 20px !important;
  background:#FBF6F0 !important; border-bottom:1px solid #EBE2D6 !important;
}
.stat-pill {
  background:#ffffff !important;
  border:1px solid #EBE2D6 !important;
  border-radius:8px !important; padding:10px 16px !important;
  min-width:0 !important; flex:1 1 0 !important;
  flex-direction:row !important; align-items:center !important; gap:10px !important;
  box-shadow:0 1px 3px rgba(26,24,48,.05) !important;
  overflow:visible !important; transition:box-shadow .15s !important;
}
.stat-pill:hover { box-shadow:0 3px 10px rgba(26,24,48,.09) !important; }
.stat-pill::after { display:none !important; }
.stat-pill.sp-blue  { border-left:3px solid #94a3b8 !important; }
.stat-pill.sp-red   { border-left:3px solid #DB5337 !important; }
.stat-pill.sp-amber { border-left:3px solid #D9912F !important; }
.stat-pill.sp-green { border-left:3px solid #E0633A !important; }
.stat-pill .num {
  font-family:"Hanken Grotesque",sans-serif !important; font-size:1.45rem !important;
  font-weight:700 !important; line-height:1 !important; letter-spacing:-.03em !important;
  color:#2A2530 !important; flex-shrink:0 !important;
}
.stat-pill.sp-red   .num { color:#DB5337 !important; }
.stat-pill.sp-amber .num { color:#D9912F !important; }
.stat-pill.sp-green .num { color:#E0633A !important; }
.stat-pill .lbl {
  font-family:"Hanken Grotesque",sans-serif !important; font-size:.71rem !important;
  font-weight:500 !important; text-transform:none !important; letter-spacing:0 !important;
  color:#8C8475 !important; margin-top:0 !important;
}

/* ── Llamar hoy — fila horizontal compacta ── */
.hoy-section { background:#ffffff !important; border-bottom:1px solid #EBE2D6 !important; padding:8px 20px !important; flex-shrink:0 !important; }
.hoy-title { font-family:"Hanken Grotesque",sans-serif !important; font-size:.68rem !important; font-weight:600 !important; text-transform:uppercase !important; letter-spacing:.1em !important; color:#E0633A !important; margin-bottom:7px !important; }
.hoy-title::after { display:none !important; }
.hoy-cards { gap:6px !important; flex-wrap:nowrap !important; align-items:stretch !important; }
/* Cada card es horizontal: avatar · nombre · días · WA · Contacte */
.hoy-card {
  display:flex !important; flex-direction:row !important;
  align-items:center !important; gap:8px !important;
  background:#FBF6F0 !important; border:1px solid #EBE2D6 !important;
  border-radius:8px !important; padding:7px 12px !important;
  width:auto !important; flex-shrink:0 !important;
  cursor:pointer !important; transition:all .12s !important;
  white-space:nowrap !important;
}
.hoy-card:hover { border-color:#d8d6f4 !important; background:#ffffff !important; box-shadow:0 1px 6px rgba(224,99,58,.09) !important; }
.hoy-card.selected { border-color:#E0633A !important; background:#F6EFE7 !important; }
/* Avatar inline */
.av-c { margin-bottom:0 !important; flex-shrink:0 !important; }
.hoy-card-name { font-family:"Hanken Grotesque",sans-serif !important; font-size:.84rem !important; font-weight:600 !important; color:#2A2530 !important; margin-bottom:0 !important; white-space:nowrap !important; }
.hoy-card-info { display:none !important; }
.hoy-card-dias { font-family:"Hanken Grotesque",sans-serif !important; font-size:.66rem !important; font-weight:600 !important; letter-spacing:0 !important; text-transform:none !important; padding:2px 7px !important; border-radius:999px !important; margin-bottom:0 !important; white-space:nowrap !important; }
.hoy-card-dias.r { border-color:rgba(239,68,68,.35) !important; color:#dc2626 !important; background:rgba(239,68,68,.06) !important; }
.hoy-card-dias.o { border-color:rgba(245,158,11,.4) !important; color:#b45309 !important; background:rgba(245,158,11,.06) !important; }
.hoy-card-dias.y { border-color:rgba(245,158,11,.35) !important; color:#b45309 !important; background:rgba(245,158,11,.05) !important; }
.hoy-card-dias.g { border-color:rgba(224,99,58,.3) !important; color:#C84E28 !important; background:rgba(224,99,58,.06) !important; }
.hoy-card-actions { display:flex !important; gap:4px !important; margin:0 !important; flex-shrink:0 !important; }
.btn-wa-sm { background:#dcfce7 !important; border:1px solid #bbf7d0 !important; color:#15803d !important; padding:3px 8px !important; font-family:"Hanken Grotesque",sans-serif !important; font-size:.66rem !important; font-weight:600 !important; text-transform:none !important; letter-spacing:0 !important; border-radius:5px !important; white-space:nowrap !important; }
.btn-wa-sm:hover { background:#bbf7d0 !important; }
.btn-cont-sm { flex:0 0 auto !important; background:#2A2530 !important; border:none !important; color:#fff !important; padding:3px 10px !important; border-radius:5px !important; font-family:"Hanken Grotesque",sans-serif !important; font-size:.7rem !important; font-weight:600 !important; text-transform:none !important; letter-spacing:0 !important; cursor:pointer !important; white-space:nowrap !important; }
.btn-cont-sm:hover:not(:disabled) { background:#E0633A !important; }
.btn-cont-sm.done { background:#FBEAE2 !important; color:#E0633A !important; cursor:default !important; }

/* ── Sin historial — oculto por defecto (demasiados chips) ── */
.sinh-section { display:none !important; }

/* ── Filter bar ── */
.filter-bar { background:#FBF6F0 !important; border-bottom:1px solid #EBE2D6 !important; padding:8px 20px !important; }
.rc { font-family:"Hanken Grotesque",sans-serif !important; letter-spacing:0 !important; color:#8C8475 !important; font-size:.76rem !important; }
.filter-select { background:#ffffff !important; border:1px solid #EBE2D6 !important; border-radius:6px !important; padding:5px 10px !important; font-family:"Hanken Grotesque",sans-serif !important; font-size:.76rem !important; color:#2A2530 !important; outline:none !important; }
.filter-select:focus { border-color:#E0633A !important; }
.view-toggle { border-color:#EBE2D6 !important; border-radius:7px !important; overflow:hidden !important; }
.vt-btn { font-family:"Hanken Grotesque",sans-serif !important; font-size:.72rem !important; text-transform:none !important; letter-spacing:0 !important; color:#8C8475 !important; background:#ffffff !important; }
.vt-btn.active { background:#E0633A !important; color:#ffffff !important; border-right-color:#E0633A !important; }

/* ── Sidebar más angosta para ganar espacio al kanban ── */
.sidebar { width:190px !important; min-width:190px !important; }

/* ── Kanban column headers → Aurora ── */
.kanban-section { background:#FBF6F0 !important; }
.kanban-wrap { padding:10px 12px !important; gap:8px !important; }
.kanban-col { width:210px !important; }
.kanban-col { border-radius:8px !important; overflow:hidden !important; }
.col-header {
  background:#ffffff !important;
  border-left:1px solid #EBE2D6 !important;
  border-right:1px solid #EBE2D6 !important;
  border-bottom:1px solid #EBE2D6 !important;
  /* border-top: colored stripe comes from inline style in renderKanban */
  padding:10px 12px !important;
}
.col-title { font-family:"Hanken Grotesque",sans-serif !important; font-size:.88rem !important; font-weight:600 !important; color:#2A2530 !important; letter-spacing:0 !important; }
.col-dot { width:8px !important; height:8px !important; border-radius:50% !important; }
.col-count { background:#F6EFE7 !important; color:#E0633A !important; border:none !important; border-radius:999px !important; font-family:"Hanken Grotesque",sans-serif !important; font-size:.7rem !important; font-weight:600 !important; padding:2px 8px !important; }
.col-cards { background:#FBF6F0 !important; border:1px solid #EBE2D6 !important; border-top:none !important; border-radius:0 !important; }
.col-empty { font-family:"Hanken Grotesque",sans-serif !important; font-size:.72rem !important; letter-spacing:0 !important; color:#B6AE9F !important; text-transform:none !important; }

/* ── Kanban cards ── */
.card { background:#ffffff !important; border:1px solid #EBE2D6 !important; border-radius:8px !important; padding:10px 12px !important; transition:all .15s !important; }
.card:hover { border-color:#d8d6f4 !important; box-shadow:0 2px 6px rgba(224,99,58,.08) !important; }
.card.selected { border-color:#E0633A !important; background:#F6EFE7 !important; }
.card.atrasado { border-left:3px solid #DB5337 !important; }
.card-top { display:flex !important; align-items:center !important; gap:6px !important; justify-content:space-between !important; }
.card-name { font-family:"Hanken Grotesque",sans-serif !important; font-size:.86rem !important; font-weight:600 !important; color:#2A2530 !important; }
.card-action { font-family:"Hanken Grotesque",sans-serif !important; font-style:normal !important; font-size:.76rem !important; color:#4A3F38 !important; margin-top:4px !important; }
.card-footer { margin-top:8px !important; }
.card-date { font-family:"Hanken Grotesque",sans-serif !important; font-size:.68rem !important; background:#F6EFE7 !important; color:#8C8475 !important; border-radius:999px !important; padding:1px 7px !important; border:none !important; }
.logro-badge { font-family:"Hanken Grotesque",sans-serif !important; font-size:.66rem !important; font-weight:600 !important; border-radius:999px !important; letter-spacing:0 !important; padding:2px 8px !important; text-transform:none !important; }
.badge { font-family:"Hanken Grotesque",sans-serif !important; font-size:.66rem !important; letter-spacing:0 !important; border-radius:999px !important; padding:2px 8px !important; }

/* ── Detail panel ── */
.detail { background:#ffffff !important; border-left:1px solid #EBE2D6 !important; }
.detail-name { font-family:"Hanken Grotesque",sans-serif !important; color:#2A2530 !important; }
.detail-cont-btn { background:#E0633A !important; border-radius:8px !important; font-family:"Hanken Grotesque",sans-serif !important; text-transform:none !important; letter-spacing:0 !important; }
.detail-cont-btn:hover { background:#C84E28 !important; }
.detail-cont-btn.done { background:#FBEAE2 !important; color:#E0633A !important; }

/* ── Modals ── */
.briefing-header { border-bottom:2px solid #2A2530 !important; }
.resultado-overlay { background:rgba(26,24,48,.45) !important; }
.resultado-modal { border-radius:12px 12px 0 0 !important; }
.res-titulo { color:#8C8475 !important; }

/* ── Accent overrides (McKinsey green → Aurora indigo) ── */
[style*="background:#86bc25"],[style*="background: #86bc25"] { background:#E0633A !important; }
[style*="color:#86bc25"],[style*="color: #86bc25"] { color:#E0633A !important; }
[style*="color:#c8e87a"],[style*="color: #c8e87a"] { color:#FBEAE2 !important; }
[style*="border-color:#86bc25"] { border-color:#E0633A !important; }

/* ════════════════════════════════════════════════════════
   WARM REDESIGN — paleta cálida y tipografía nueva
   primary #E0633A coral · bg #FBF6F0 crema · ink #2A2530
   Fuentes: Bricolage Grotesque (títulos) · Hanken Grotesque (body)
   ════════════════════════════════════════════════════════ */
:root {
  --wr-primary:   #E0633A;
  --wr-primary-d: #c4431e;
  --wr-soft:      #FBE9E0;
  --wr-soft-b:    #F2C4B0;
  --wr-bg:        #FBF6F0;
  --wr-sf2:       #F6EFE7;
  --wr-line:      #EBE2D6;
  --wr-line-s:    #DED2C2;
  --wr-ink:       #2A2530;
  --wr-mute:      #8C8475;
  --wr-mute2:     #B6AE9F;
  --wr-wa:        #1FB855;
  --wr-wa-d:      #149B45;
  --wr-radius:    18px;
  --wr-radius-sm: 12px;
}

/* Background warm cream */
body,
.main-content,.view-container,main,.main,
.kanban-section { background:var(--wr-bg) !important; }

/* Topbar button warm */
.btn-topbar {
  background:var(--wr-sf2) !important; border:1px solid var(--wr-line) !important;
  color:var(--wr-ink) !important; border-radius:9px !important;
}
.btn-topbar:hover { background:var(--wr-soft) !important; border-color:var(--wr-soft-b) !important; color:var(--wr-primary) !important; }

/* Kanban card hover → coral */
.card:hover { border-color:var(--wr-soft-b) !important; box-shadow:0 2px 6px rgba(224,99,58,.1) !important; }
.card.selected { border-color:var(--wr-primary) !important; background:var(--wr-soft) !important; }

/* Sidebar active → coral */
.nav-item.active { background:var(--wr-soft) !important; border-left-color:var(--wr-primary) !important; color:var(--wr-primary-d) !important; }
.fb.on { background:var(--wr-soft) !important; border-left-color:var(--wr-primary) !important; color:var(--wr-primary-d) !important; }

/* Sync dot coral */
.sync-dot { background:var(--wr-primary) !important; }

/* Detail button coral */
.detail-cont-btn { background:var(--wr-primary) !important; }
.detail-cont-btn:hover { background:var(--wr-primary-d) !important; }
</style>

<script>
(function(){
  /* ── Data helpers ── */
  function fmtFecha(d){var m=d.getMonth()+1,day=d.getDate(),y=d.getFullYear();return day+'/'+m+'/'+y;}
  function fromSupa(c){
    var nombre=c.nombre||c.cliente||'';
    var fuc=c.fecha_ultimo_contacto||'';
    var dias=parseDias(fuc);
    var pl=prioFromDias(dias);
    var etapa=c.etapa?normEtapa(c.etapa):computeEtapa({etapa:'',prioridad:pl[0],dias_desde_contacto:dias});
    var tel=c.telefono||'';
    var waUrl=c.whatsapp_link||buildWaUrl(tel,'');
    return {
      id:c.id,nombre:nombre,nombre_corto:nombre.split(' ')[0],
      telefono:tel,whatsapp_link:waUrl,whatsapp_url:waUrl,
      antecedente:c.antecedente||'',necesidad:c.necesidad||'',
      profesion:c.profesion||'',grupo_familiar:c.grupo_familiar||'',
      religion:c.religion||'',proxima_accion:c.proxima_accion||'',
      observaciones:c.observaciones||'',referido:'',
      fecha_ultimo_contacto:fuc,fecha_proxima:c.fecha_proxima_accion||'',
      fecha_nacimiento:c.fecha_cumpleanos||'',
      logros:(c.logros||'Sin Avance').trim()||'Sin Avance',
      etapa:etapa,tipo:normTipo(c.tipo||''),
      alerta:c.alerta||(dias===null?'SIN FECHA':dias>30?'ATRASADO':''),
      dias_desde_contacto:dias,prioridad:pl[0],prioridad_color:pl[1],scripts:[],
    };
  }

  /* ── Avatar helpers ── */
  function avIni(nm){var p=(nm||'').trim().split(' ');return((p[0]||'')[0]||'').toUpperCase()+((p[1]||'')[0]||'').toUpperCase();}
  function avBg(nm){
    var pal=['#DB5337','#D9912F','#10b981','#3b82f6','#8b5cf6','#ec4899','#06b6d4','#E0633A'];
    var h=0,s=nm||'';for(var i=0;i<s.length;i++)h=s.charCodeAt(i)+((h<<5)-h);
    return pal[Math.abs(h)%pal.length];
  }
  var AV_STYLE='width:{S}px;height:{S}px;border-radius:50%;background:{C};color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:{F};flex-shrink:0';

  /* ── Patch renderHoy: inject avatar circles ── */
  if(typeof window.renderHoy==='function'){
    var _rh=window.renderHoy;
    window.renderHoy=function(){
      _rh.call(this);
      document.querySelectorAll('#hoyCards .hoy-card').forEach(function(card){
        if(card.querySelector('.av-c'))return;
        var ne=card.querySelector('.hoy-card-name');if(!ne)return;
        var nm=ne.textContent.trim();
        var av=document.createElement('div');
        av.className='av-c';
        av.style.cssText=AV_STYLE.replace('{S}','26').replace('{C}',avBg(nm)).replace('{F}','.66rem');
        av.textContent=avIni(nm);
        card.insertBefore(av,card.firstChild);
      });
    };
  }

  /* ── Patch renderKanban: add avatar dots + merge Media/Tibio for Gabriela ── */
  if(typeof window.renderKanban==='function'){
    var _rk=window.renderKanban;
    window.renderKanban=function(arr){
      _rk.call(this,arr);
      document.querySelectorAll('.card-top').forEach(function(top){
        if(top.querySelector('.av-d'))return;
        var ne=top.querySelector('.card-name');if(!ne)return;
        var nm=ne.textContent.trim();
        var av=document.createElement('div');
        av.className='av-d';
        av.style.cssText=AV_STYLE.replace('{S}','22').replace('{C}',avBg(nm)).replace('{F}','.6rem');
        av.textContent=avIni(nm);
        top.insertBefore(av,ne);
      });
      /* Merge Media + Tibio columns for Gabriela */
      if(window._AGENTE_KEY==='gabriela'){
        var mediaCol=null,tibioCol=null;
        document.querySelectorAll('.kanban-col').forEach(function(col){
          var t=col.querySelector('.col-title');
          if(!t)return;
          var txt=t.textContent.trim();
          if(txt==='Media')mediaCol=col;
          if(txt==='Tibio')tibioCol=col;
        });
        if(mediaCol&&tibioCol){
          var tc=tibioCol.querySelector('.col-cards');
          var mc=mediaCol.querySelector('.col-cards');
          if(tc&&mc){while(tc.firstChild)mc.appendChild(tc.firstChild);}
          var mT=mediaCol.querySelector('.col-title');
          if(mT)mT.textContent='Media / Tibio';
          var mCnt=mediaCol.querySelector('.col-count');
          var tCnt=tibioCol.querySelector('.col-count');
          if(mCnt&&tCnt)mCnt.textContent=(parseInt(mCnt.textContent)||0)+(parseInt(tCnt.textContent)||0);
          tibioCol.style.display='none';
        }
      }
    };
  }

  /* ── Greeting header ── */
  (function(){
    var DIAS=['domingo','lunes','martes','miércoles','jueves','viernes','sábado'];
    var MESES=['enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre','octubre','noviembre','diciembre'];
    var d=new Date();
    var fecha=DIAS[d.getDay()]+' · '+d.getDate()+' de '+MESES[d.getMonth()];
    var agEl=document.querySelector('.topbar-agent');
    var agName=agEl?agEl.textContent.split('·')[0].trim():'';
    var greet=agName?'Buenos días, <span style="color:#E0633A">'+agName+'</span>':'Bienvenida';
    var div=document.createElement('div');
    div.id='aurora-greet';
    div.style.cssText='padding:8px 20px;background:#ffffff;border-bottom:1px solid #EBE2D6;flex-shrink:0;display:flex;align-items:center;gap:16px';
    div.innerHTML='<div style="font-family:Inter,sans-serif;font-size:.66rem;font-weight:600;text-transform:uppercase;letter-spacing:.1em;color:#B6AE9F">'+fecha+'</div>'
      +'<div style="font-family:Inter,sans-serif;font-size:.95rem;font-weight:700;color:#2A2530">'+greet+'</div>';
    var main=document.querySelector('main.main')||document.querySelector('.main');
    if(main&&!document.getElementById('aurora-greet'))main.insertBefore(div,main.firstChild);
  })();

  /* ── Supabase loader ── */
  function cargarDesdeSupabase(){
    setSyncState('loading','Conectando...');
    fetch('/contactos',{credentials:'same-origin'})
      .then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})
      .then(function(rows){
        DATA=rows.map(fromSupa);
        setSyncState('ok','Supabase ● '+new Date().toLocaleTimeString('es-AR')+' — '+DATA.length+' contactos');
        actualizarUI();
        setTimeout(mostrarBriefing,400);
      })
      .catch(function(err){setSyncState('error','Error Supabase: '+err.message);});
  }

  /* ── Patch guardarResultado → Supabase PUT ── */
  var _guardarOrig=window.guardarResultado;
  window.guardarResultado=function(resultado){
    var idx=selectedResultIdx;
    _guardarOrig(resultado);
    if(idx>=0&&DATA[idx]&&DATA[idx].id){
      fetch('/contactos/'+DATA[idx].id,{
        method:'PUT',credentials:'same-origin',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({fecha_ultimo_contacto:fmtFecha(new Date()),logros:resultado})
      });
    }
  };

  /* ── "+ Contacto" button ── */
  var btnN=document.createElement('button');
  btnN.className='btn-topbar';
  btnN.innerHTML='+ Contacto';
  btnN.style.cssText='background:#FBEAE2;border-color:#d8d6f4;color:#C84E28;font-weight:600;font-family:Inter,system-ui,sans-serif';
  btnN.onmouseover=function(){this.style.background='#dbd9f7';};
  btnN.onmouseout=function(){this.style.background='#FBEAE2';};
  btnN.onclick=function(){document.getElementById('mtnOv').classList.remove('hidden');};
  var acts=document.querySelector('.topbar-actions');
  if(acts)acts.insertBefore(btnN,acts.firstChild);

  /* ── Nuevo Contacto modal ── */
  document.body.insertAdjacentHTML('beforeend',[
    '<style>',
    '#mtnOv{font-family:Inter,system-ui,sans-serif}',
    '#mtnOv .mtn-card{background:#fff;border-radius:14px;padding:28px;width:440px;box-shadow:0 8px 32px rgba(26,24,48,.12);border:1px solid #EBE2D6}',
    '#mtnOv .mtn-kicker{font-size:.7rem;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:#E0633A;margin-bottom:4px}',
    '#mtnOv h3{font-size:1.1rem;font-weight:700;color:#2A2530;margin-bottom:18px}',
    '#mtnOv .mtn-grid{display:grid;gap:10px}',
    '#mtnOv .mtn-row{display:grid;grid-template-columns:1fr 1fr;gap:10px}',
    '#mtnOv .mtn-field{display:flex;flex-direction:column;gap:4px}',
    '#mtnOv .mtn-field label{font-size:.71rem;font-weight:500;color:#8C8475}',
    '#mtnOv input,#mtnOv select{padding:9px 10px;border:1px solid #EBE2D6;background:#FBF6F0;color:#2A2530;border-radius:8px;font-size:.84rem;font-family:inherit;outline:none}',
    '#mtnOv input:focus,#mtnOv select:focus{border-color:#E0633A;box-shadow:0 0 0 3px #FBEAE2}',
    '#mtnOv .mtn-foot{display:flex;gap:8px;margin-top:18px}',
    '#mtnOv .mtn-save{flex:1;background:#2A2530;color:#fff;border:none;padding:11px;border-radius:8px;font-weight:700;font-size:.86rem;cursor:pointer;font-family:inherit}',
    '#mtnOv .mtn-save:hover{background:#E0633A}',
    '#mtnOv .mtn-cancel{flex:0 0 auto;background:transparent;color:#8C8475;border:1px solid #EBE2D6;padding:11px 18px;border-radius:8px;font-size:.84rem;cursor:pointer;font-family:inherit}',
    '#mtnOv .mtn-cancel:hover{background:#FBF6F0}',
    '</style>',
    '<div id="mtnOv" class="resultado-overlay hidden" onclick="if(event.target===this)this.classList.add(\'hidden\')">',
    '<div class="mtn-card">',
    '<div class="mtn-kicker">CRM · MT90 Tracción</div>',
    '<h3>Nuevo contacto</h3>',
    '<div class="mtn-grid">',
    '<div class="mtn-field"><label>Nombre *</label><input id="mtnNom" placeholder="Cómo lo vas a buscar"></div>',
    '<div class="mtn-row">',
    '<div class="mtn-field"><label>Teléfono <span style="color:#B6AE9F;font-weight:400">sin +54</span></label><input id="mtnTel" placeholder="11 5926 7961"></div>',
    '<div class="mtn-field"><label>Etapa</label><select id="mtnEtapa"><option value="">— opcional —</option><option value="Caliente">Caliente</option><option value="Media">Media</option><option value="Tibio">Tibio</option><option value="Fria">Fría</option></select></div>',
    '</div>',
    '<div class="mtn-field"><label>Antecedente</label><input id="mtnAnte" placeholder="Cómo lo conociste · referido, radar, open house…"></div>',
    '<div class="mtn-field"><label>Necesidad</label><input id="mtnNec" placeholder="Qué busca o qué tiene · venta, alquiler, ACM…"></div>',
    '<div class="mtn-field"><label>Fecha último contacto <span style="color:#B6AE9F;font-weight:400">dd/mm/aaaa</span></label><input id="mtnFuc" placeholder="27 / 05 / 2026"></div>',
    '</div>',
    '<div class="mtn-foot">',
    '<button class="mtn-save" onclick="guardarNuevoContacto()">Guardar contacto</button>',
    '<button class="mtn-cancel" onclick="document.getElementById(\'mtnOv\').classList.add(\'hidden\')">Cancelar</button>',
    '</div></div></div>'
  ].join(''));

  window.guardarNuevoContacto=function(){
    var nom=document.getElementById('mtnNom').value.trim();
    if(!nom){alert('El nombre es obligatorio');return;}
    var tel=document.getElementById('mtnTel').value.trim();
    fetch('/contactos',{
      method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        nombre:nom,cliente:nom,telefono:tel,
        whatsapp_link:tel?'https://wa.me/54'+tel.replace(/\D/g,''):'',
        antecedente:document.getElementById('mtnAnte').value.trim(),
        necesidad:document.getElementById('mtnNec').value.trim(),
        fecha_ultimo_contacto:document.getElementById('mtnFuc').value.trim(),
        etapa:document.getElementById('mtnEtapa').value||null,
      })
    }).then(function(r){
      if(!r.ok)throw new Error('Error al guardar');
      document.getElementById('mtnOv').classList.add('hidden');
      ['mtnNom','mtnTel','mtnAnte','mtnNec','mtnFuc'].forEach(function(id){document.getElementById(id).value='';});
      document.getElementById('mtnEtapa').value='';
      cargarDesdeSupabase();
    }).catch(function(err){alert('Error: '+err.message);});
  };

  /* ── Botón editar + eliminar contacto en panel de detalle ── */
  (function(){
    // Modal de edición
    document.body.insertAdjacentHTML('beforeend',[
      '<style>',
      '#editOv{font-family:Inter,system-ui,sans-serif}',
      '#editOv .edit-card{background:#fff;border-radius:14px;padding:26px;width:460px;box-shadow:0 8px 32px rgba(26,24,48,.14);border:1px solid #EBE2D6}',
      '#editOv .edit-kicker{font-size:.7rem;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:#E0633A;margin-bottom:4px}',
      '#editOv h3{font-size:1.05rem;font-weight:700;color:#2A2530;margin:0 0 16px}',
      '#editOv .edit-grid{display:grid;gap:10px}',
      '#editOv .edit-row{display:grid;grid-template-columns:1fr 1fr;gap:10px}',
      '#editOv .edit-field{display:flex;flex-direction:column;gap:4px}',
      '#editOv .edit-field label{font-size:.71rem;font-weight:500;color:#8C8475}',
      '#editOv input,#editOv select{padding:9px 10px;border:1px solid #EBE2D6;background:#FBF6F0;color:#2A2530;border-radius:8px;font-size:.84rem;font-family:inherit;outline:none}',
      '#editOv input:focus,#editOv select:focus{border-color:#E0633A;box-shadow:0 0 0 3px #FBEAE2}',
      '#editOv .edit-foot{display:flex;gap:8px;margin-top:18px}',
      '#editOv .edit-save{flex:1;background:#2A2530;color:#fff;border:none;padding:11px;border-radius:8px;font-weight:700;font-size:.86rem;cursor:pointer;font-family:inherit}',
      '#editOv .edit-save:hover{background:#E0633A}',
      '#editOv .edit-cancel{flex:0 0 auto;background:transparent;color:#8C8475;border:1px solid #EBE2D6;padding:11px 18px;border-radius:8px;font-size:.84rem;cursor:pointer;font-family:inherit}',
      '#editOv .edit-cancel:hover{background:#FBF6F0}',
      '</style>',
      '<div id="editOv" class="resultado-overlay hidden" onclick="if(event.target===this)this.classList.add(\'hidden\')">',
      '<div class="edit-card">',
      '<div class="edit-kicker">CRM · MT90 Tracción</div>',
      '<h3>Editar contacto</h3>',
      '<div class="edit-grid">',
      '<div class="edit-row">',
      '<div class="edit-field"><label>Nombre *</label><input id="edNom" placeholder="Nombre"></div>',
      '<div class="edit-field"><label>Teléfono</label><input id="edTel" placeholder="11 5926 7961"></div>',
      '</div>',
      '<div class="edit-row">',
      '<div class="edit-field"><label>Etapa</label><select id="edEtapa"><option value="">Sin Etapa</option><option value="Caliente">Caliente</option><option value="Media">Media</option><option value="Tibio">Tibio</option><option value="Fria">Fría</option></select></div>',
      '<div class="edit-field"><label>Último contacto</label><input id="edFuc" placeholder="dd/mm/aaaa"></div>',
      '</div>',
      '<div class="edit-field"><label>Antecedente</label><input id="edAnte" placeholder="Cómo lo conociste"></div>',
      '<div class="edit-field"><label>Necesidad</label><input id="edNec" placeholder="Qué busca o qué tiene"></div>',
      '<div class="edit-field"><label>Próxima acción</label><input id="edPA" placeholder="Siguiente paso concreto"></div>',
      '</div>',
      '<div class="edit-foot">',
      '<button class="edit-save" onclick="window.guardarEdicion()">Guardar cambios</button>',
      '<button class="edit-cancel" onclick="document.getElementById(\'editOv\').classList.add(\'hidden\')">Cancelar</button>',
      '</div></div></div>'
    ].join(''));

    window.abrirEdicion=function(){
      var c=DATA[selectedIdx];
      if(!c)return;
      document.getElementById('edNom').value=c.nombre||'';
      document.getElementById('edTel').value=c.telefono||'';
      document.getElementById('edEtapa').value=c.etapa||'';
      document.getElementById('edFuc').value=c.fecha_ultimo_contacto||'';
      document.getElementById('edAnte').value=c.antecedente||'';
      document.getElementById('edNec').value=c.necesidad||'';
      document.getElementById('edPA').value=c.proxima_accion||'';
      document.getElementById('editOv').classList.remove('hidden');
    };

    window.guardarEdicion=function(){
      var c=DATA[selectedIdx];
      if(!c||!c.id)return;
      var nom=document.getElementById('edNom').value.trim();
      if(!nom){alert('El nombre es obligatorio');return;}
      var tel=document.getElementById('edTel').value.trim();
      fetch('/contactos/'+c.id,{
        method:'PUT',credentials:'same-origin',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({
          nombre:nom,cliente:nom,telefono:tel,
          whatsapp_link:tel?'https://wa.me/54'+tel.replace(/\D/g,''):'',
          etapa:document.getElementById('edEtapa').value||null,
          fecha_ultimo_contacto:document.getElementById('edFuc').value.trim(),
          antecedente:document.getElementById('edAnte').value.trim(),
          necesidad:document.getElementById('edNec').value.trim(),
          proxima_accion:document.getElementById('edPA').value.trim(),
        })
      }).then(function(r){
        if(!r.ok)throw new Error('HTTP '+r.status);
        document.getElementById('editOv').classList.add('hidden');
        cargarDesdeSupabase();
      }).catch(function(e){alert('Error al guardar: '+e.message);});
    };

    // Botón Editar
    var btnE=document.createElement('button');
    btnE.id='dEditarBtn';
    btnE.textContent='Editar contacto';
    btnE.style.cssText='width:100%;margin-top:10px;padding:8px;background:#E0633A;border:none;color:#fff;border-radius:7px;font-family:Inter,sans-serif;font-size:.76rem;font-weight:600;cursor:pointer;transition:all .15s';
    btnE.onmouseover=function(){this.style.background='#C84E28';};
    btnE.onmouseout=function(){this.style.background='#E0633A';};
    btnE.onclick=function(){window.abrirEdicion();};

    // Botón Eliminar
    var btnD=document.createElement('button');
    btnD.id='dEliminarBtn';
    btnD.textContent='Eliminar contacto';
    btnD.style.cssText='width:100%;margin-top:6px;padding:8px;background:transparent;border:1px solid #fecaca;color:#dc2626;border-radius:7px;font-family:Inter,sans-serif;font-size:.76rem;font-weight:600;cursor:pointer;transition:all .15s';
    btnD.onmouseover=function(){this.style.background='#fef2f2';};
    btnD.onmouseout=function(){this.style.background='transparent';};
    btnD.onclick=function(){
      var c=DATA[selectedIdx];
      if(!c||!c.id)return;
      if(!confirm('¿Eliminar a '+c.nombre+'? Esta acción no se puede deshacer.'))return;
      fetch('/contactos/'+c.id,{method:'DELETE',credentials:'same-origin'})
        .then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})
        .then(function(){cerrarDetalle();cargarDesdeSupabase();})
        .catch(function(e){alert('Error al eliminar: '+e.message);});
    };

    var contBtn=document.getElementById('dContBtn');
    if(contBtn&&contBtn.parentNode){
      contBtn.parentNode.insertBefore(btnE,contBtn.nextSibling);
      contBtn.parentNode.insertBefore(btnD,btnE.nextSibling);
    }
  })();

  /* ════════════════════════════════════════════════════
     MODO REVISIÓN — recorre todos los contactos uno a uno
     ════════════════════════════════════════════════════ */
  (function(){
    var _tib=(window._AGENTE_KEY==='gabriela')?1:2;
    var STAGE_ORD={Caliente:0,Media:1,Tibio:_tib,Fria:3,'Sin Etapa':4,'':4};
    var rvList=[],rvIdx=0;

    function buildRevList(){
      var a=(typeof DATA!=='undefined'?DATA:[]).slice();
      a.sort(function(x,y){
        var d=(STAGE_ORD[x.etapa]||4)-(STAGE_ORD[y.etapa]||4);
        return d!==0?d:(y.dias_desde_contacto||0)-(x.dias_desde_contacto||0);
      });
      return a;
    }

    function getAgNom(){
      var g=document.getElementById('aurora-greet');
      if(g){var m=g.textContent.match(/[Bb]uenos\s+\S+[,\s]+(\S+)/);if(m&&m[1])return m[1];}
      return 'tu agente';
    }

    function waTpl(c){
      var nom=(c.nombre||'').split(' ')[0]||'Hola';
      var nec=c.necesidad||'el inmueble';
      var ag=getAgNom();
      var e=c.etapa||'';
      if(e==='Caliente')
        return'Hola '+nom+'! ¿Cómo va todo? Te escribo para ver cómo estamos con lo de '+nec+'. Cualquier novedad me avisás 🏠';
      if(e==='Media')
        return'Hola '+nom+'! ¿Cómo estás? Quería ver si seguís con planes de '+nec+'. Estoy disponible cuando lo necesites 👋';
      if(e==='Tibio')
        return'Hola '+nom+'! Soy '+ag+' de RE/MAX. Hablamos hace un tiempo sobre '+nec+'. Cuando quieras retomamos, sin apuro 😊';
      return'Hola '+nom+'! Soy '+ag+' de RE/MAX. Hace un tiempo hablamos sobre '+nec+'. ¿Sigue vigente el tema? 🙌';
    }

    function etColor(e){
      return{Caliente:'#DB5337',Media:'#D9912F',Tibio:'#f97316',Fria:'#3b82f6'}[e]||'#6b7280';
    }

    /* ── Botón "Revisión" en topbar ── */
    var rvBtn=document.createElement('button');
    rvBtn.className='btn-topbar';
    rvBtn.innerHTML='&#128203; Revisión';
    rvBtn.style.cssText='background:#2A2530;border:1px solid #2A2530;color:#fff;font-weight:700;font-family:Inter,system-ui,sans-serif';
    rvBtn.onmouseover=function(){this.style.background='#E0633A';this.style.borderColor='#E0633A';};
    rvBtn.onmouseout=function(){this.style.background='#2A2530';this.style.borderColor='#2A2530';};
    rvBtn.onclick=function(){window.abrirRevision();};
    var acts=document.querySelector('.topbar-actions');
    if(acts)acts.appendChild(rvBtn);

    /* ── Modal HTML ── */
    document.body.insertAdjacentHTML('beforeend',[
      '<style>',
      '#rvOv{font-family:Inter,system-ui,sans-serif;position:fixed;inset:0;background:rgba(10,6,30,.74);z-index:9999;display:flex;align-items:center;justify-content:center;backdrop-filter:blur(3px)}',
      '#rvOv.hidden{display:none!important}',
      '#rvCard{background:#fff;border-radius:18px;width:min(940px,96vw);max-height:93vh;overflow:hidden;display:flex;flex-direction:column;box-shadow:0 28px 72px rgba(10,6,30,.32);border:1px solid #EBE2D6}',
      '#rvHead{background:#0f0a28;padding:14px 22px;display:flex;align-items:center;gap:12px}',
      '#rvHead .rv-ttl{color:#fff;font-weight:700;font-size:.95rem;flex:1}',
      '#rvHead .rv-etapa-strip{font-size:.7rem;font-weight:700;padding:2px 10px;border-radius:10px;color:#fff;letter-spacing:.04em;text-transform:uppercase}',
      '#rvHead .rv-prog-txt{color:rgba(255,255,255,.45);font-size:.75rem;white-space:nowrap}',
      '#rvHead .rv-x{background:transparent;border:none;color:rgba(255,255,255,.45);font-size:1.1rem;cursor:pointer;padding:4px 8px;border-radius:6px;line-height:1}',
      '#rvHead .rv-x:hover{color:#fff;background:rgba(255,255,255,.1)}',
      '#rvBody{display:flex;flex:1;overflow:hidden;min-height:0}',
      '#rvLeft{width:220px;min-width:220px;padding:24px 18px 20px;display:flex;flex-direction:column;align-items:center;gap:11px;border-right:1px solid #EBE2D6;background:#f8f7fd;overflow-y:auto}',
      '#rvAv{border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:1.6rem;color:#fff;width:76px;height:76px;flex-shrink:0}',
      '#rvNom{font-weight:700;font-size:1rem;color:#2A2530;text-align:center;line-height:1.25}',
      '#rvEt{font-size:.68rem;font-weight:700;letter-spacing:.07em;text-transform:uppercase;padding:3px 12px;border-radius:12px;color:#fff}',
      '#rvDias{font-size:.77rem;color:#8C8475;font-weight:500;text-align:center}',
      '#rvAlert{font-size:.72rem;font-weight:600;padding:3px 10px;border-radius:6px;background:#fef2f2;color:#dc2626;border:1px solid #fecaca;text-align:center;display:none}',
      '#rvWABtn{width:100%;padding:9px;background:#25d366;color:#fff;border:none;border-radius:9px;font-weight:700;font-size:.79rem;cursor:pointer;font-family:inherit}',
      '#rvWABtn:hover{background:#1db855}',
      '#rvRight{flex:1;padding:22px 26px;overflow-y:auto;display:flex;flex-direction:column;gap:16px}',
      '.rv-lbl{font-size:.67rem;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:#8C8475;margin-bottom:5px}',
      '.rv-lbl.accent{color:#E0633A}',
      '.rv-lbl.green{color:#16a34a}',
      '.rv-chips{display:flex;flex-wrap:wrap;gap:6px}',
      '.rv-chip{font-size:.75rem;padding:3px 11px;background:#f0f0f9;color:#C84E28;border-radius:6px;font-weight:500;border:1px solid #e0e0f5}',
      '#rvPA{width:100%;min-height:88px;padding:10px 13px;border:2px solid #E0633A;border-radius:10px;font-family:inherit;font-size:.87rem;color:#2A2530;resize:vertical;outline:none;background:#fff;box-sizing:border-box;transition:border-color .15s}',
      '#rvPA:focus{border-color:#C84E28;box-shadow:0 0 0 3px #FBEAE2}',
      '#rvPA::placeholder{color:#a09fc0}',
      '#rvWAMsg{width:100%;min-height:76px;padding:10px 13px;border:1px solid #bbf7d0;border-radius:10px;font-family:inherit;font-size:.83rem;color:#2A2530;resize:vertical;outline:none;background:#f0fdf4;box-sizing:border-box}',
      '#rvWAMsg:focus{border-color:#25d366;box-shadow:0 0 0 3px #dcfce7;background:#fff}',
      '.rv-wa-btns{display:flex;gap:8px;margin-top:6px;flex-wrap:wrap}',
      '.rv-wa-btns button{padding:7px 14px;border-radius:8px;font-size:.77rem;font-weight:700;cursor:pointer;font-family:inherit;border:1px solid #bbf7d0;background:#f0fdf4;color:#16a34a;transition:background .15s}',
      '.rv-wa-btns button:hover{background:#dcfce7}',
      '#rvFoot{padding:13px 22px;border-top:1px solid #EBE2D6;display:flex;align-items:center;gap:10px;background:#fff}',
      '#rvPrev{background:#FBF6F0;color:#2A2530;border:1px solid #EBE2D6;padding:9px 18px;border-radius:9px;font-weight:600;font-size:.84rem;cursor:pointer;font-family:inherit}',
      '#rvPrev:hover:not(:disabled){background:#EBE2D6}',
      '#rvPrev:disabled{opacity:.35;cursor:default}',
      '#rvNext{background:#2A2530;color:#fff;border:none;padding:9px 22px;border-radius:9px;font-weight:700;font-size:.84rem;cursor:pointer;font-family:inherit;margin-left:auto}',
      '#rvNext:hover{background:#E0633A}',
      '#rvBar{flex:1;height:4px;background:#EBE2D6;border-radius:2px;overflow:hidden;max-width:300px}',
      '#rvFill{height:100%;background:#E0633A;border-radius:2px;transition:width .3s}',
      '</style>',
      '<div id="rvOv" class="hidden" onclick="if(event.target===this)window.cerrarRevision()">',
      '<div id="rvCard">',
      '<div id="rvHead">',
      '<div class="rv-ttl">&#128203; Modo Revisión</div>',
      '<span id="rvEtapaStrip" class="rv-etapa-strip"></span>',
      '<div class="rv-prog-txt" id="rvProgTxt"></div>',
      '<button class="rv-x" onclick="window.cerrarRevision()" title="Cerrar">&#x2715;</button>',
      '</div>',
      '<div id="rvBody">',
      '<div id="rvLeft">',
      '<div id="rvAv"></div>',
      '<div id="rvNom"></div>',
      '<span id="rvEt"></span>',
      '<div id="rvDias"></div>',
      '<div id="rvAlert"></div>',
      '<button id="rvWABtn" onclick="window.rvAbrirWADirecto()">&#128222; WhatsApp</button>',
      '</div>',
      '<div id="rvRight">',
      '<div><div class="rv-lbl">Contexto</div><div class="rv-chips" id="rvChips"></div></div>',
      '<div>',
      '<div class="rv-lbl accent">&#9733; Próxima acción <span style="font-size:.63rem;font-weight:400;text-transform:none;letter-spacing:0;color:#a09fc0">(se guarda al avanzar)</span></div>',
      '<textarea id="rvPA" placeholder="¿Cuál es el siguiente paso concreto con este contacto?"></textarea>',
      '</div>',
      '<div>',
      '<div class="rv-lbl green">&#128172; Mensaje WhatsApp</div>',
      '<textarea id="rvWAMsg" placeholder="Mensaje sugerido — editá antes de enviar…"></textarea>',
      '<div class="rv-wa-btns">',
      '<button onclick="window.rvCopiarWA()" id="rvCopyBtn">&#128203; Copiar</button>',
      '<button onclick="window.rvAbrirWAWeb()">&#9654; Abrir en WhatsApp Web</button>',
      '</div>',
      '</div>',
      '</div>',
      '</div>',
      '<div id="rvFoot">',
      '<button id="rvPrev" onclick="window.rvAnterior()" disabled>&#8592; Anterior</button>',
      '<div id="rvBar"><div id="rvFill" style="width:0%"></div></div>',
      '<button id="rvNext" onclick="window.rvSiguiente()">Guardar y siguiente &#8594;</button>',
      '</div>',
      '</div>',
      '</div>'
    ].join(''));

    function rvMostrar(idx){
      var c=rvList[idx];if(!c)return;
      // left panel
      var av=document.getElementById('rvAv');
      av.style.background=avBg(c.nombre);
      av.textContent=avIni(c.nombre);
      document.getElementById('rvNom').textContent=c.nombre||'—';
      var etEl=document.getElementById('rvEt');
      etEl.textContent=c.etapa||'Sin Etapa';
      etEl.style.background=etColor(c.etapa);
      var d=c.dias_desde_contacto||0;
      document.getElementById('rvDias').textContent=d===1?'1 día sin contacto':d+' días sin contacto';
      var al=document.getElementById('rvAlert');
      if(c.alerta){al.textContent=c.alerta;al.style.display='block';}else{al.style.display='none';}
      // strip in header
      var strip=document.getElementById('rvEtapaStrip');
      strip.textContent=c.etapa||'Sin Etapa';
      strip.style.background=etColor(c.etapa);
      // right panel
      var chips='';
      if(c.antecedente)chips+='<span class="rv-chip">'+c.antecedente+'</span>';
      if(c.necesidad)chips+='<span class="rv-chip">'+c.necesidad+'</span>';
      if(c.prioridad)chips+='<span class="rv-chip" style="background:#fff7ed;color:#c2410c;border-color:#fed7aa">'+c.prioridad+'</span>';
      document.getElementById('rvChips').innerHTML=chips||'<span class="rv-chip" style="background:#f8fafc;color:#94a3b8;border-color:#e2e8f0">Sin datos</span>';
      document.getElementById('rvPA').value=c.proxima_accion||'';
      document.getElementById('rvWAMsg').value=waTpl(c);
      // progress
      var tot=rvList.length;
      document.getElementById('rvProgTxt').textContent=(idx+1)+' / '+tot;
      document.getElementById('rvFill').style.width=Math.round((idx+1)/tot*100)+'%';
      // nav buttons
      var prev=document.getElementById('rvPrev');
      prev.disabled=(idx===0);
      prev.style.opacity=(idx===0)?'.35':'1';
      document.getElementById('rvNext').textContent=(idx===tot-1)?'Finalizar revisión ✓':'Guardar y siguiente →';
    }

    window.abrirRevision=function(){
      rvList=buildRevList();
      if(!rvList.length){alert('No hay contactos para revisar.');return;}
      rvIdx=0;
      rvMostrar(0);
      document.getElementById('rvOv').classList.remove('hidden');
    };

    window.cerrarRevision=function(){
      document.getElementById('rvOv').classList.add('hidden');
    };

    window.rvAnterior=function(){
      if(rvIdx>0){rvIdx--;rvMostrar(rvIdx);}
    };

    window.rvSiguiente=function(){
      var c=rvList[rvIdx];
      var pa=document.getElementById('rvPA').value.trim();
      var req;
      if(pa!==(c.proxima_accion||'').trim()){
        req=fetch('/contactos/'+c.id,{
          method:'PUT',credentials:'same-origin',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({proxima_accion:pa})
        }).then(function(){c.proxima_accion=pa;});
      }else{req=Promise.resolve();}
      req.then(function(){
        if(rvIdx<rvList.length-1){rvIdx++;rvMostrar(rvIdx);}
        else{window.cerrarRevision();cargarDesdeSupabase();}
      }).catch(function(e){alert('Error al guardar: '+e.message);});
    };

    window.rvAbrirWADirecto=function(){
      var c=rvList[rvIdx];
      if(c&&c.whatsapp_url)window.open(c.whatsapp_url,'_blank');
    };

    window.rvCopiarWA=function(){
      var msg=document.getElementById('rvWAMsg').value;
      var btn=document.getElementById('rvCopyBtn');
      (navigator.clipboard?navigator.clipboard.writeText(msg):Promise.resolve()).then(function(){
        btn.textContent='✓ Copiado!';
        setTimeout(function(){btn.innerHTML='&#128203; Copiar';},2200);
      });
    };

    window.rvAbrirWAWeb=function(){
      var c=rvList[rvIdx];if(!c)return;
      var msg=encodeURIComponent(document.getElementById('rvWAMsg').value);
      var phone='';
      if(c.whatsapp_url){var m=c.whatsapp_url.match(/wa\.me\/(\d+)/);if(m)phone=m[1];}
      window.open('https://wa.me/'+(phone?phone:'')+'?text='+msg,'_blank');
    };

  })();
  /* ════════════════════════════════════════════════════ */

  /* ════════════════════════════════════════════════════
     VISTA HOY — rediseño cálido (PersonCards + Modo Enfoque)
     Basado en Tracción - Rediseño UX.html
     ════════════════════════════════════════════════════ */
  (function(){
    var _e=function(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');};
    var _hoyActivo=false;
    var _modoEnfoque=false;
    var _enfIdx=0;
    var _hechos={}; // {id: bool}

    /* ── Helpers ── */
    var MESES_H=['enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre','octubre','noviembre','diciembre'];
    function tiempoSinH(d){
      if(d===null||d===undefined)return 'Sin fecha de contacto';
      if(d<7)return 'Hace '+d+' día'+(d===1?'':'s');
      if(d<60)return 'Hace '+d+' días';
      var m=Math.round(d/30);
      if(m<12)return 'Hace '+m+' meses sin hablar';
      return 'Hace más de '+Math.floor(d/365)+' año'+(d>=730?'s':'');
    }
    function esUrg(d){return d!==null&&d!==undefined&&d>120;}
    function esCumpleHoyH(fn){
      if(!fn)return false;
      var now=new Date();
      var mm=String(now.getMonth()+1).padStart(2,'0');
      var dd=String(now.getDate()).padStart(2,'0');
      if(fn.includes('-'))return fn.slice(5)===mm+'-'+dd;
      var p=fn.split('/');
      if(p.length>=2)return p[0].padStart(2,'0')===dd&&p[1].padStart(2,'0')===mm;
      return false;
    }
    function lunesH(){var d=new Date();d.setDate(d.getDate()-((d.getDay()+6)%7));return d;}
    function fechaCortaH(d){return d.getDate()+' de '+MESES_H[d.getMonth()];}
    function etapaC(e){return{Caliente:'#DB5337',Media:'#D9912F',Tibio:'#D9912F',Fria:'#5E86B8'}[e]||'#A89C8C';}
    function etapaS(e){return{Caliente:'#FBE7E0',Media:'#FAF0DC',Tibio:'#FAF0DC',Fria:'#E8EFF7'}[e]||'#F0EAE0';}
    function getAgH(){
      var g=document.getElementById('aurora-greet');
      if(g){var m=g.textContent.match(/[Bb]uenos\s+\S+[,\s]+(\S+)/);if(m&&m[1])return m[1];}
      return 'vos';
    }
    function buildListaH(){
      if(typeof DATA==='undefined')return[];
      var list=DATA.filter(function(c){
        var d=c.dias_desde_contacto||0;
        if(esCumpleHoyH(c.fecha_nacimiento))return true;
        if(c.etapa==='Caliente')return true;
        if(c.alerta==='ATRASADO')return true;
        if(c.etapa==='Media'&&d>20)return true;
        if(c.etapa==='Tibio'&&d>30)return true;
        if(c.etapa==='Fria'&&d>60)return true;
        return false;
      });
      list.sort(function(a,b){
        var ca=esCumpleHoyH(a.fecha_nacimiento)?0:1,cb=esCumpleHoyH(b.fecha_nacimiento)?0:1;
        if(ca!==cb)return ca-cb;
        var PA={Caliente:0,Media:1,Tibio:1,Fria:2,'Sin Etapa':3,'':3};
        var ea=PA[a.etapa]!==undefined?PA[a.etapa]:3,eb=PA[b.etapa]!==undefined?PA[b.etapa]:3;
        if(ea!==eb)return ea-eb;
        return(b.dias_desde_contacto||0)-(a.dias_desde_contacto||0);
      });
      return list.slice(0,60);
    }
    function waMsgH(c){
      var nom=(c.nombre||'').split(' ')[0]||'Hola';
      var nec=c.necesidad||'el inmueble';
      var ag=getAgH();
      var e=c.etapa||'';
      if(esCumpleHoyH(c.fecha_nacimiento))return'¡Feliz cumpleaños, '+nom+'! Te deseo un día hermoso. Un fuerte abrazo 🎂';
      if(e==='Caliente')return'Hola '+nom+'! ¿Cómo va todo? Te escribo para ver cómo estamos con lo de '+nec+'. Cualquier novedad me avisás 🏠';
      if(e==='Media'||e==='Tibio')return'Hola '+nom+'! ¿Cómo estás? Quería ver si seguís con planes de '+nec+'. Estoy disponible cuando lo necesites 👋';
      return'Hola '+nom+'! Soy '+ag+' de RE/MAX. Hace un tiempo hablamos sobre '+nec+'. ¿Sigue vigente? 🙌';
    }

    /* ── Botón "Hoy" en topbar ── */
    var hoyTabBtn=document.createElement('button');
    hoyTabBtn.id='btnVistaHoy';
    hoyTabBtn.innerHTML='☀ Hoy';
    hoyTabBtn.style.cssText='background:#FBE9E0;border:1px solid #F2C4B0;color:#E0633A;font-weight:700;font-family:"Hanken Grotesque",Inter,system-ui,sans-serif;font-size:.78rem;padding:5px 14px;border-radius:9px;cursor:pointer;transition:all .15s';
    hoyTabBtn.onmouseover=function(){this.style.background='#F2C4B0';};
    hoyTabBtn.onmouseout=function(){if(!_hoyActivo)this.style.background='#FBE9E0';};
    hoyTabBtn.onclick=function(){window.toggleVistaHoy();};
    var topActs=document.querySelector('.topbar-actions');
    if(topActs)topActs.insertBefore(hoyTabBtn,topActs.firstChild);

    /* ── Overlay HTML + CSS ── */
    document.body.insertAdjacentHTML('beforeend',[
      '<style>',
      '#vhOv{position:fixed;inset:0;top:48px;background:#FBF6F0;z-index:500;overflow-y:auto;display:none;font-family:"Hanken Grotesque",Inter,system-ui,sans-serif}',
      '#vhOv.activo{display:block}',
      /* ── Topbar ── */
      '#vhBar{background:#fff;border-bottom:1px solid #EBE2D6;padding:12px 20px;display:flex;align-items:center;gap:10px;position:sticky;top:0;z-index:2}',
      '#vhBar .vb-cerrar{background:#F6EFE7;border:1px solid #EBE2D6;color:#8C8475;padding:6px 14px;border-radius:9px;font-size:.78rem;font-weight:600;cursor:pointer;font-family:inherit;transition:all .15s}',
      '#vhBar .vb-cerrar:hover{background:#EBE2D6;color:#2A2530}',
      '#vhBar .vb-modo{display:flex;gap:4px;background:#F6EFE7;padding:4px;border-radius:999px;margin-left:auto}',
      '#vhBar .vb-modo button{padding:7px 16px;border-radius:999px;font-weight:600;font-size:.75rem;color:#8C8475;background:transparent;border:none;cursor:pointer;font-family:inherit;transition:all .14s}',
      '#vhBar .vb-modo button.active{background:#fff;color:#2A2530;box-shadow:0 1px 3px rgba(60,40,20,.07)}',
      '#vhContent{max-width:760px;margin:0 auto;padding:32px 20px 100px}',
      /* ── Greeting ── */
      '.vh-greeting{margin-bottom:26px}',
      '.vh-prep-chip{display:inline-flex;align-items:center;gap:7px;background:#FBE9E0;color:#E0633A;font-weight:700;font-size:.75rem;padding:5px 13px;border-radius:999px;margin-bottom:12px}',
      '.vh-hello{font-family:"Bricolage Grotesque",Inter,system-ui,sans-serif;font-size:2rem;font-weight:700;letter-spacing:-.02em;line-height:1.15;margin:0 0 6px;color:#2A2530}',
      '.vh-hello .acc{color:#E0633A}',
      '.vh-sub{font-size:1rem;color:#8C8475;margin:0}',
      '.vh-sub b{color:#2A2530;font-weight:700}',
      /* ── Birthday banner ── */
      '.vh-bday{display:flex;align-items:center;gap:14px;background:linear-gradient(100deg,#FDF1E3,#FBE7EE);border:1px solid #F3D9C4;border-radius:16px;padding:14px 18px;margin-bottom:16px;cursor:pointer;transition:transform .14s,box-shadow .16s}',
      '.vh-bday:hover{transform:translateY(-1px);box-shadow:0 4px 12px rgba(194,85,61,.1)}',
      '.vh-bday-ic{font-size:22px;flex-shrink:0;color:#C2553D}',
      '.vh-bday-tx{flex:1;font-size:.85rem;color:#2A2530;line-height:1.4}',
      '.vh-bday-tx b{font-weight:700}',
      '.vh-bday-go{font-size:.82rem;font-weight:700;color:#C2553D;white-space:nowrap}',
      /* ── Day bar ── */
      '.vh-daybar{display:flex;align-items:center;gap:14px;background:#fff;border:1px solid #EBE2D6;border-radius:16px;padding:14px 18px;margin-bottom:20px;box-shadow:0 1px 3px rgba(60,40,20,.04)}',
      '.vh-daybar .db-count{font-weight:700;font-size:.87rem;white-space:nowrap;color:#2A2530}',
      '.vh-daybar .db-count b{color:#149B45}',
      '.vh-daybar .db-track{flex:1;height:10px;background:#F6EFE7;border-radius:999px;overflow:hidden}',
      '.vh-daybar .db-fill{height:100%;background:#1FB855;border-radius:999px;transition:width .4s cubic-bezier(.4,0,.2,1)}',
      /* ── PersonCard ── */
      '.pc{background:#fff;border:1px solid #EBE2D6;border-radius:18px;padding:20px 22px;box-shadow:0 1px 3px rgba(60,40,20,.04);transition:box-shadow .18s,border-color .18s;margin-bottom:12px}',
      '.pc:hover{box-shadow:0 4px 16px rgba(60,40,20,.07);border-color:#DED2C2}',
      '.pc.done{opacity:.5;background:#F6EFE7}',
      '.pc.is-bday{border-color:#F3D9C4}',
      '.pc-top{display:flex;align-items:center;gap:13px;cursor:pointer}',
      '.pc-av{border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:800;color:#fff;flex-shrink:0;width:48px;height:48px;font-family:"Bricolage Grotesque",Inter,sans-serif;font-size:1rem}',
      '.pc-id{flex:1;min-width:0}',
      '.pc-name{font-weight:700;font-size:1.05rem;letter-spacing:-.01em;margin:0;color:#2A2530;font-family:"Bricolage Grotesque",Inter,sans-serif}',
      '.pc-need{font-size:.83rem;color:#8C8475;margin:2px 0 0}',
      '.pc-stag{display:inline-flex;align-items:center;gap:6px;padding:5px 12px 5px 10px;border-radius:999px;font-size:.75rem;font-weight:700;flex-shrink:0}',
      '.pc-stag .sd{width:7px;height:7px;border-radius:50%}',
      '.pc-action{margin:14px 0 0;padding:11px 14px;background:#F6EFE7;border-radius:12px;font-size:.86rem;color:#2A2530;display:flex;gap:8px;align-items:flex-start;line-height:1.45}',
      '.pc-action .lbl{font-weight:700;color:#E0633A;white-space:nowrap}',
      '.pc-meta{margin-top:10px;font-size:.78rem;color:#B6AE9F;font-weight:500}',
      '.pc-meta.warn{color:#DB5337;font-weight:600}',
      '.pc-acts{display:flex;gap:9px;margin-top:16px;flex-wrap:wrap}',
      '.pc-btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;padding:11px 18px;border-radius:12px;font-weight:700;font-size:.85rem;cursor:pointer;border:none;font-family:inherit;transition:all .14s;white-space:nowrap}',
      '.pc-btn:active{transform:scale(.97)}',
      '.pc-btn.wa{background:#1FB855;color:#fff;flex:1;min-width:120px}.pc-btn.wa:hover{background:#149B45}',
      '.pc-btn.done-btn{background:#fff;color:#2A2530;border:1.5px solid #DED2C2}.pc-btn.done-btn:hover{background:#F6EFE7}',
      '.pc-btn.done-btn.is-done{background:#2A2530;color:#fff;border-color:#2A2530}',
      '.pc-btn.ghost{background:transparent;color:#8C8475;padding:11px 13px}.pc-btn.ghost:hover{background:#F6EFE7;color:#2A2530}',
      /* ── All done ── */
      '.vh-alldone{text-align:center;padding:60px 24px;background:#fff;border-radius:22px;border:1px solid #EBE2D6}',
      '.vh-alldone .ad-em{font-size:3rem;margin-bottom:10px}',
      '.vh-alldone h2{font-family:"Bricolage Grotesque",Inter,sans-serif;font-size:1.5rem;font-weight:700;margin:0 0 6px;color:#2A2530}',
      '.vh-alldone p{color:#8C8475;margin:0;font-size:.93rem}',
      /* ── Focus mode ── */
      '.vh-focus-prog{display:flex;align-items:center;justify-content:space-between;margin-bottom:20px;gap:14px}',
      '.vh-focus-prog .fp-label{font-weight:600;color:#8C8475;font-size:.82rem;white-space:nowrap}',
      '.vh-focus-prog .fp-track{flex:1;height:8px;background:#F6EFE7;border-radius:999px;overflow:hidden}',
      '.vh-focus-prog .fp-fill{height:100%;background:#E0633A;border-radius:999px;transition:width .4s ease}',
      '.vh-fcard{background:#fff;border:1px solid #EBE2D6;border-radius:22px;box-shadow:0 4px 20px rgba(60,40,20,.08);padding:36px 38px 30px;text-align:center}',
      '.vh-fcard .fc-av{width:80px;height:80px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:1.6rem;color:#fff;margin:0 auto 14px;font-family:"Bricolage Grotesque",Inter,sans-serif}',
      '.vh-fcard .fc-name{font-family:"Bricolage Grotesque",Inter,sans-serif;font-size:1.6rem;font-weight:700;margin:0 0 5px;color:#2A2530}',
      '.vh-fcard .fc-meta{color:#8C8475;font-size:.87rem;margin:0 0 16px}',
      '.vh-fcard .fc-chips{display:flex;gap:7px;justify-content:center;flex-wrap:wrap;margin-bottom:22px}',
      '.vh-fcard .fc-chip{padding:6px 13px;border-radius:999px;background:#F6EFE7;color:#8C8475;font-size:.78rem;font-weight:600}',
      '.vh-fblock{text-align:left;margin-bottom:18px}',
      '.vh-fblock .fblbl{font-size:.72rem;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:#B6AE9F;margin-bottom:7px}',
      '.vh-fblock .fbtx{font-size:1rem;font-weight:600;color:#2A2530;line-height:1.45}',
      '.vh-fblock .fbmsg{background:#F1FAF4;border:1px solid #CDEBD8;border-radius:12px;padding:14px 16px;font-size:.9rem;color:#1F4D33;line-height:1.5}',
      '.vh-fcta{display:flex;gap:11px;margin-top:24px}',
      '.vh-fcta .pc-btn.wa{flex:1;padding:14px;font-size:.96rem}',
      '.vh-fnext{display:flex;gap:11px;margin-top:10px}',
      '.fc-next-btn{flex:1;background:#E0633A;color:#fff;padding:14px;border-radius:13px;font-weight:700;font-size:.96rem;border:none;cursor:pointer;font-family:inherit;transition:filter .15s}',
      '.fc-next-btn:hover{filter:brightness(1.08)}',
      '.fc-back-btn{background:#fff;border:1.5px solid #DED2C2;color:#8C8475;padding:14px 20px;border-radius:13px;font-weight:600;font-size:.84rem;cursor:pointer;font-family:inherit}',
      '.fc-back-btn:hover{color:#2A2530}',
      '</style>',
      '<div id="vhOv">',
      '<div id="vhBar">',
      '<button class="vb-cerrar" onclick="window.toggleVistaHoy()">← Kanban</button>',
      '<div class="vb-modo">',
      '<button id="vbLista" class="active" onclick="window.vhSetModo(false)">Lista del día</button>',
      '<button id="vbEnfoque" onclick="window.vhSetModo(true)">Modo enfoque</button>',
      '</div>',
      '</div>',
      '<div id="vhContent"></div>',
      '</div>'
    ].join(''));

    /* ── Render funciones ── */

    function vhRenderLista(lista){
      var total=lista.length;
      var hechos=lista.filter(function(c){return _hechos[c.id];}).length;
      var pct=total?Math.round(hechos/total*100):0;
      var cumpleHoy=lista.filter(function(c){return esCumpleHoyH(c.fecha_nacimiento)&&!_hechos[c.id];});
      var ag=getAgH();
      var lunes=fechaCortaH(lunesH());
      var pendientes=total-hechos;

      var html='';
      // Greeting
      html+='<div class="vh-greeting">';
      html+='<div class="vh-prep-chip">✦ Preparado por Tracción · '+lunes+'</div>';
      html+='<h1 class="vh-hello">Buenos días, <span class="acc">'+_e(ag)+'</span></h1>';
      if(hechos<total){
        html+='<p class="vh-sub">Esta semana revisé tus <b>'+(typeof DATA!=='undefined'?DATA.length:0)+' contactos</b> y te separé <b>'+pendientes+'</b> para saludar. Empezá por arriba.</p>';
      } else {
        html+='<p class="vh-sub">¡Hablaste con todos los que te preparé! Tu semana está al día. 🎉</p>';
      }
      html+='</div>';

      // Birthday banner
      if(cumpleHoy.length){
        var cb=cumpleHoy[0];
        var cbIdx=DATA.indexOf(cb);
        html+='<div class="vh-bday" onclick="cerrarVistaHoyTemp();abrirDetalle('+cbIdx+')">';
        html+='<span class="vh-bday-ic">🎂</span>';
        html+='<div class="vh-bday-tx"><b>Hoy cumple '+_e(cb.nombre.split(' ')[0])+(cumpleHoy.length>1?' y '+(cumpleHoy.length-1)+' más':'')+'.</b> Buena excusa para saludar y mantener el vínculo cálido.</div>';
        html+='<span class="vh-bday-go">Saludar →</span>';
        html+='</div>';
      }

      // Day bar
      if(total){
        html+='<div class="vh-daybar">';
        html+='<span class="db-count"><b>'+hechos+'</b> de '+total+' contactados</span>';
        html+='<div class="db-track"><div class="db-fill" style="width:'+pct+'%"></div></div>';
        html+='</div>';
      }

      // All done
      if(hechos>=total&&total>0){
        html+='<div class="vh-alldone"><div class="ad-em">✅</div><h2>¡Listo por hoy!</h2><p>Hablaste con las '+total+' personas de tu lista. Mañana te preparo la próxima tanda.</p></div>';
        document.getElementById('vhContent').innerHTML=html;
        return;
      }

      // PersonCards — pendientes primero, luego completados
      var pendList=lista.filter(function(c){return!_hechos[c.id];});
      var doneList=lista.filter(function(c){return _hechos[c.id];});
      var ordered=pendList.concat(doneList);

      ordered.forEach(function(c){
        var i=lista.indexOf(c);
        var idx=DATA.indexOf(c);
        var isDone=!!_hechos[c.id];
        var isBday=esCumpleHoyH(c.fecha_nacimiento);
        var urgente=esUrg(c.dias_desde_contacto);
        var stColor=etapaC(c.etapa),stSoft=etapaS(c.etapa);
        var pa=isBday?'Saludar por su cumpleaños':c.proxima_accion||c.antecedente||'';
        var msg=waMsgH(c);
        var waUrl=c.whatsapp_url||c.whatsapp_link||'';
        // WA URL with pre-filled message
        var waHref=waUrl;
        if(waUrl&&msg){var ph=waUrl.replace(/.*wa\.me\//,'').replace(/[^\d]/,'');if(ph)waHref='https://wa.me/'+ph+'?text='+encodeURIComponent(msg);}
        html+='<div class="pc'+(isDone?' done':'')+(isBday?' is-bday':'')+'" id="vhpc'+i+'">';
        if(isBday)html+='<div style="display:inline-flex;align-items:center;gap:6px;font-size:.75rem;font-weight:700;color:#C2553D;background:#FDF1E3;padding:4px 11px;border-radius:999px;margin-bottom:10px">🎂 Hoy cumple años</div>';
        html+='<div class="pc-top" onclick="cerrarVistaHoyTemp();abrirDetalle('+idx+')">';
        html+='<div class="pc-av" style="background:'+avBg(c.nombre)+'">'+avIni(c.nombre)+'</div>';
        html+='<div class="pc-id"><p class="pc-name">'+_e(c.nombre)+'</p><p class="pc-need">'+_e(c.necesidad||c.antecedente||'')+'</p></div>';
        html+='<span class="pc-stag" style="background:'+stSoft+';color:'+stColor+'"><span class="sd" style="background:'+stColor+'"></span>'+_e(c.etapa||'Sin etapa')+'</span>';
        html+='</div>';
        if(pa){html+='<div class="pc-action"><span class="lbl">Hacer:</span><span>'+_e(pa)+'</span></div>';}
        var diasTxt=tiempoSinH(c.dias_desde_contacto);
        html+='<div class="pc-meta'+(urgente?' warn':'')+'">'+_e(diasTxt)+'</div>';
        html+='<div class="pc-acts">';
        html+='<button class="pc-btn wa" onclick="window.open(\''+waHref+'\',\'_blank\')">📱 '+( isBday?'Saludar':'WhatsApp')+'</button>';
        html+='<button class="pc-btn done-btn'+(isDone?' is-done':'')+'" onclick="window.vhToggleDone('+i+','+idx+',this)">✓ '+(isDone?'Ya hablé':'Marcar como hablado')+'</button>';
        html+='<button class="pc-btn ghost" onclick="cerrarVistaHoyTemp();abrirDetalle('+idx+')">Ver ficha</button>';
        html+='</div>';
        html+='</div>';
      });

      document.getElementById('vhContent').innerHTML=html;
    }

    function vhRenderEnfoque(lista){
      var pendientes=lista.filter(function(c){return!_hechos[c.id];});
      var total=lista.length;
      var hechos=total-pendientes.length;

      if(_enfIdx>=pendientes.length&&pendientes.length>0)_enfIdx=0;
      var p=pendientes[_enfIdx];

      var html='';

      if(!pendientes.length){
        html='<div class="vh-alldone"><div class="ad-em">✅</div><h2>¡Listo por hoy!</h2><p>Hablaste con las '+total+' personas de tu lista. Mañana te preparo la próxima tanda.</p></div>';
        document.getElementById('vhContent').innerHTML=html;
        return;
      }

      // Progress
      html+='<div class="vh-focus-prog">';
      html+='<span class="fp-label">Persona '+(hechos+1)+' de '+total+'</span>';
      html+='<div class="fp-track"><div class="fp-fill" style="width:'+(total?Math.round(hechos/total*100):0)+'%"></div></div>';
      html+='<span class="fp-label">'+(total-hechos)+' por hablar</span>';
      html+='</div>';

      // Focus card
      var msg=waMsgH(p);
      var waUrl=p.whatsapp_url||p.whatsapp_link||'';
      var waHref=waUrl;
      if(waUrl&&msg){var ph=waUrl.replace(/.*wa\.me\//,'').replace(/[^\d]/,'');if(ph)waHref='https://wa.me/'+ph+'?text='+encodeURIComponent(msg);}
      var chips=[p.necesidad,p.antecedente].filter(Boolean);
      var pa=p.proxima_accion||'Contactar y ver en qué podés ayudar';

      html+='<div class="vh-fcard">';
      html+='<div class="fc-av" style="background:'+avBg(p.nombre)+'">'+avIni(p.nombre)+'</div>';
      html+='<h2 class="fc-name">'+_e(p.nombre)+'</h2>';
      html+='<p class="fc-meta">'+_e(tiempoSinH(p.dias_desde_contacto))+' · '+_e(p.etapa||'Sin etapa')+'</p>';
      if(chips.length){
        html+='<div class="fc-chips">';
        chips.forEach(function(ch){html+='<span class="fc-chip">'+_e(ch)+'</span>';});
        html+='</div>';
      }
      html+='<div class="vh-fblock"><div class="fblbl">🎯 Qué querés lograr</div><div class="fbtx">'+_e(pa)+'</div></div>';
      if(msg){html+='<div class="vh-fblock"><div class="fblbl">💬 Mensaje listo para enviar</div><div class="fbmsg">'+_e(msg)+'</div></div>';}
      html+='<div class="vh-fcta"><button class="pc-btn wa" onclick="window.open(\''+waHref+'\',\'_blank\')">📱 Abrir en WhatsApp</button></div>';
      html+='<div class="vh-fnext">';
      if(_enfIdx>0)html+='<button class="fc-back-btn" onclick="window.vhEnfAnterior()">← Anterior</button>';
      var pIdx=DATA.indexOf(p);
      html+='<button class="fc-next-btn" onclick="window.vhEnfSiguiente('+pIdx+')">Listo, siguiente →</button>';
      html+='</div>';
      html+='</div>';

      document.getElementById('vhContent').innerHTML=html;
    }

    function vhRender(){
      var lista=buildListaH();
      if(_modoEnfoque){vhRenderEnfoque(lista);}
      else{vhRenderLista(lista);}
    }

    window.vhSetModo=function(enfoque){
      _modoEnfoque=enfoque;
      _enfIdx=0;
      document.getElementById('vbLista').classList.toggle('active',!enfoque);
      document.getElementById('vbEnfoque').classList.toggle('active',enfoque);
      vhRender();
    };

    window.toggleVistaHoy=function(){
      _hoyActivo=!_hoyActivo;
      var ov=document.getElementById('vhOv');
      var btn=document.getElementById('btnVistaHoy');
      if(_hoyActivo){
        vhRender();
        ov.classList.add('activo');
        btn.style.background='#F2C4B0';
        btn.style.borderColor='#E0633A';
        btn.style.color='#E0633A';
      } else {
        ov.classList.remove('activo');
        btn.style.background='#FBE9E0';
        btn.style.borderColor='#F2C4B0';
        btn.style.color='#E0633A';
      }
    };

    window.cerrarVistaHoyTemp=function(){
      if(_hoyActivo)document.getElementById('vhOv').classList.remove('activo');
    };

    window.vhToggleDone=function(li,idx,btn){
      var c=DATA[idx];if(!c)return;
      _hechos[c.id]=!_hechos[c.id];
      if(_hechos[c.id]){
        // Save date to Supabase
        var hoy=new Date();
        var fec=(hoy.getDate()+'').padStart(2,'0')+'/'+(hoy.getMonth()+1+'').padStart(2,'0')+'/'+hoy.getFullYear();
        fetch('/contactos/'+c.id,{method:'PUT',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({fecha_ultimo_contacto:fec})})
          .then(function(r){return r.json();}).then(function(){c.fecha_ultimo_contacto=fec;c.dias_desde_contacto=0;}).catch(function(){});
      }
      // Re-render after brief delay for visual feedback
      btn.textContent=_hechos[c.id]?'✓ Ya hablé':'Marcar como hablado';
      setTimeout(function(){vhRender();},600);
    };

    window.vhEnfSiguiente=function(idx){
      var c=DATA[idx];if(!c)return;
      _hechos[c.id]=true;
      var hoy=new Date();
      var fec=(hoy.getDate()+'').padStart(2,'0')+'/'+(hoy.getMonth()+1+'').padStart(2,'0')+'/'+hoy.getFullYear();
      fetch('/contactos/'+c.id,{method:'PUT',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify({fecha_ultimo_contacto:fec})})
        .then(function(r){return r.json();}).then(function(){c.fecha_ultimo_contacto=fec;c.dias_desde_contacto=0;}).catch(function(){});
      var lista=buildListaH();
      var pendientes=lista.filter(function(x){return!_hechos[x.id];});
      if(_enfIdx>=pendientes.length-1)_enfIdx=0; else _enfIdx=0;
      vhRenderEnfoque(lista);
    };

    window.vhEnfAnterior=function(){
      if(_enfIdx>0){_enfIdx--;vhRender();}
    };

    // Activar Vista Hoy por defecto cuando carga
    document.addEventListener('DOMContentLoaded',function(){
      setTimeout(function(){if(typeof DATA!=='undefined'&&DATA.length)window.toggleVistaHoy();},600);
    });

  })();
  /* ════════════════════════════════════════════════════ */

  /* ── Editar contacto desde el panel de detalle ── */
  (function(){
    var _esc=function(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');};

    /* Botón "Editar" — se inserta junto al botón Eliminar */
    var eBtn=document.createElement('button');
    eBtn.id='dEditarBtn';
    eBtn.textContent='Editar contacto';
    eBtn.style.cssText='width:100%;margin-top:6px;padding:8px;background:transparent;border:1px solid #d8d6f4;color:#C84E28;border-radius:7px;font-family:Inter,sans-serif;font-size:.76rem;font-weight:600;cursor:pointer;transition:all .15s';
    eBtn.onmouseover=function(){this.style.background='#FBEAE2';};
    eBtn.onmouseout=function(){this.style.background='transparent';};
    eBtn.onclick=function(){window.toggleEdicionContacto();};
    var elimBtn=document.getElementById('dEliminarBtn');
    if(elimBtn&&elimBtn.parentNode)elimBtn.parentNode.insertBefore(eBtn,elimBtn);

    window.toggleEdicionContacto=function(){
      var c=DATA[selectedIdx];if(!c)return;
      var fieldsEl=document.getElementById('dFields');if(!fieldsEl)return;
      if(document.getElementById('dEditForm')){
        _restoreFields(c);
        document.getElementById('dEditarBtn').textContent='Editar contacto';
        return;
      }
      document.getElementById('dEditarBtn').textContent='Cancelar';
      var etapas=['Caliente','Media','Tibio','Fria','Sin Etapa'];
      var etapaOpts=etapas.map(function(e){
        return '<option value="'+e+'"'+(c.etapa===e?' selected':'')+'>'+e+'</option>';
      }).join('');
      fieldsEl.innerHTML=[
        '<div id="dEditForm" style="display:flex;flex-direction:column;gap:9px">',
        '<style>',
        '#dEditForm .ef-lbl{font-size:.65rem;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:#8C8475;margin-bottom:3px}',
        '#dEditForm input,#dEditForm select,#dEditForm textarea{width:100%;padding:8px 10px;border:1px solid #EBE2D6;background:#FBF6F0;color:#2A2530;border-radius:7px;font-family:Inter,sans-serif;font-size:.83rem;box-sizing:border-box;outline:none}',
        '#dEditForm input:focus,#dEditForm select:focus,#dEditForm textarea:focus{border-color:#E0633A;box-shadow:0 0 0 2px #FBEAE2;background:#fff}',
        '#dEditForm textarea{min-height:58px;resize:vertical}',
        '</style>',
        '<div><div class="ef-lbl">Etapa</div><select id="deEtapa">'+etapaOpts+'</select></div>',
        '<div><div class="ef-lbl">Próxima acción</div><textarea id="dePA">'+_esc(c.proxima_accion||'')+'</textarea></div>',
        '<div><div class="ef-lbl">Necesidad</div><input id="deNec" value="'+_esc(c.necesidad||'')+'"></div>',
        '<div><div class="ef-lbl">Antecedente</div><input id="deAnte" value="'+_esc(c.antecedente||'')+'"></div>',
        '<div><div class="ef-lbl">Teléfono <span style="font-weight:400;text-transform:none;letter-spacing:0;color:#a09fc0">sin +54</span></div><input id="deTel" value="'+_esc(c.telefono||'')+'"></div>',
        '<div><div class="ef-lbl">Último contacto</div><input id="deFuc" value="'+_esc(c.fecha_ultimo_contacto||'')+'" placeholder="dd/mm/aaaa"></div>',
        '<button id="dGuardarBtn" onclick="window.guardarEdicionContacto()" style="background:#2A2530;color:#fff;border:none;padding:10px;border-radius:8px;font-weight:700;font-size:.83rem;cursor:pointer;font-family:Inter,sans-serif;width:100%;margin-top:2px;transition:background .15s">Guardar cambios</button>',
        '</div>'
      ].join('');
    };

    window.guardarEdicionContacto=function(){
      var c=DATA[selectedIdx];if(!c||!c.id)return;
      var etapa   =document.getElementById('deEtapa').value;
      var pa      =document.getElementById('dePA').value.trim();
      var nec     =document.getElementById('deNec').value.trim();
      var ante    =document.getElementById('deAnte').value.trim();
      var tel     =document.getElementById('deTel').value.trim();
      var fuc     =document.getElementById('deFuc').value.trim();
      var payload ={etapa:etapa,proxima_accion:pa,necesidad:nec,antecedente:ante,telefono:tel,fecha_ultimo_contacto:fuc};
      if(tel)payload.whatsapp_link='https://wa.me/54'+tel.replace(/\D/g,'');
      var btn=document.getElementById('dGuardarBtn');
      btn.textContent='Guardando...';btn.disabled=true;
      fetch('/contactos/'+c.id,{
        method:'PUT',credentials:'same-origin',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify(payload)
      }).then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})
      .then(function(){
        Object.assign(c,payload);
        if(tel)c.whatsapp_url='https://wa.me/54'+tel.replace(/\D/g,'');
        _restoreFields(c);
        var eb=document.getElementById('dEditarBtn');
        eb.textContent='✓ Guardado';eb.style.background='#dcfce7';eb.style.borderColor='#bbf7d0';eb.style.color='#16a34a';
        setTimeout(function(){eb.textContent='Editar contacto';eb.style.background='transparent';eb.style.borderColor='#d8d6f4';eb.style.color='#C84E28';},2200);
        cargarDesdeSupabase();
      }).catch(function(e){btn.textContent='Guardar cambios';btn.disabled=false;alert('Error al guardar: '+e.message);});
    };

    function _restoreFields(c){
      var fields=[
        ['Etapa',c.etapa],['Telefono',c.telefono],['Antecedente',c.antecedente],
        ['Necesidad',c.necesidad],['Proxima Accion',c.proxima_accion],
        ['Ult. Contacto',c.fecha_ultimo_contacto],['Observaciones',c.observaciones],
      ];
      var el=document.getElementById('dFields');if(!el)return;
      el.innerHTML=fields.filter(function(f){return f[1];}).map(function(f){
        return '<div class="detail-field"><div class="detail-field-label">'+f[0]+'</div>'
          +'<div class="detail-field-val">'+_esc(f[1])+'</div></div>';
      }).join('')||'<div class="detail-field"><div class="detail-field-val em">Sin datos adicionales</div></div>';
      var eb=document.getElementById('dEditarBtn');
      if(eb)eb.textContent='Editar contacto';
    }
  })();

  window.sincronizar=cargarDesdeSupabase;
  window.cargarTodo=cargarDesdeSupabase;
  cargarDesdeSupabase();
})();
</script>
"""

@app.route("/sw.js")
def sw_js():
    # Servido desde la raíz (no /static/sw.js) a propósito: el scope de un
    # service worker es por default la carpeta donde vive el archivo, y
    # necesitamos que cubra /crm para que el navegador lo considere instalable.
    return app.send_static_file("sw.js")


@app.route("/crm")
@login_required
def crm():
    agente_key = session.get("agente_key", "gabriela")
    agente_data = obtener_agentes().get(agente_key, {})
    agente_nombre = agente_data.get("nombre", agente_key.capitalize())
    return render_template("crm.html", agente_key=agente_key, agente_nombre=agente_nombre)


@app.route("/")
@login_required
def index():
    sid = get_sid()
    if sid not in _agentes:
        _agentes[sid] = session.get("agente_key", "gabriela")
    return render_template("index.html", agentes=obtener_agentes(), agente_activo=_agentes[sid])


@app.route("/set_agente", methods=["POST"])
@login_required
def set_agente():
    sid = get_sid()
    data = request.get_json()
    _agentes[sid]     = data.get("agente", "gabriela")
    _historiales[sid] = []
    return {"ok": True}


@app.route("/limpiar", methods=["POST"])
@login_required
def limpiar():
    sid = get_sid()
    _historiales[sid] = []
    return {"ok": True}


@app.route("/chat", methods=["POST"])
@login_required
def chat():
    sid       = get_sid()
    data      = request.get_json()
    mensaje   = data.get("mensaje", "").strip()
    con_radar = data.get("con_radar", False)

    if not mensaje:
        return {"error": "Mensaje vacío"}, 400

    agente_key  = _agentes.get(sid, "gabriela")
    _agentes_dict = obtener_agentes()
    agente_info = _agentes_dict.get(agente_key) or next(iter(_agentes_dict.values()), {})
    history     = _historiales.get(sid, [])

    system = cfg.SYSTEM_PROMPT
    system += f"\n\nAgente activo: {agente_info['nombre']} — {agente_info.get('oficina','')}"
    system += f"\nEmail: {agente_info['email']}"
    system += f"\nBarrios que trabaja: {', '.join(agente_info['barrios'])}"

    if con_radar:
        radar_ctx = cargar_radar_hoy(agente_key)
        system += radar_ctx if radar_ctx else \
            "\n\n[No se encontró radar del día. Podés pegar los datos directamente en el chat.]"

    history.append({"role": "user", "content": mensaje})

    def generar():
        respuesta_completa = ""
        try:
            with client.messages.stream(
                model=cfg.MODELO,
                max_tokens=2048,
                system=system,
                messages=history,
            ) as stream:
                for texto in stream.text_stream:
                    respuesta_completa += texto
                    yield f"data: {json.dumps({'texto': texto})}\n\n"

        except anthropic.AuthenticationError:
            yield f"data: {json.dumps({'error': 'API key inválida. Configurá ANTHROPIC_API_KEY en config_ia.py'})}\n\n"
            return
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            return

        history.append({"role": "assistant", "content": respuesta_completa})
        if len(history) > 40:
            history[:] = history[-40:]
        _historiales[sid] = history
        yield f"data: {json.dumps({'fin': True})}\n\n"

    return Response(generar(), mimetype="text/event-stream",
                    headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


ACM_PROMPT = """Generá un ACM profesional en español. Fecha: {fecha_hoy}.

{premium_nota}
DATOS DE COMPARABLES:
{datos}

═══ CÁLCULO DEL PRECIO ═══

1. FILTRO DE BARRIO: descartá comparables de barrios con precio/m² estructuralmente distinto al objetivo. Solo usá barrios limítrofes equivalentes si quedan menos de 4 válidos.

2. FILTRO DE SUPERFICIE: quedate con los 8-12 comparables más cercanos en m² (±25%, ampliable a ±35%). Descartá outliers con precio/m² más de 2× o menos de 0.5× el promedio.

3. PRECIO/M²: promedio de comparables válidos × 0.95 (corrección portal→cierre; si es PREMIUM no aplicar).

4. PRECIO BASE:
   - Solo cubiertos: m²_cub × precio/m²
   - Con semi/desc: (m²_cub × P) + (m²_semi × P × 0.50) + (m²_desc × P × 0.30)

5. AJUSTES (solo los que aplican con datos disponibles):
   Estado: a estrenar +8% · muy bueno +4% · bueno 0% · regular −8% · a refaccionar −15%
   Ubicación: frente +5% · contrafrente −5% · lateral 0%
   Antigüedad: >50 años −10% · 30-50 años −6% · 15-30 años −3%
   Otros: sin amenities donde mayoría tiene −5% · con amenities premium +6%
   Cochera: con cochera cuando la mayoría de comparables no tiene +3% · sin cochera cuando la mayoría sí tiene −3%
   Ascensor: sin ascensor en edificio de más de 1 piso −6% · sin ascensor en PB o 1er piso sin ajuste · con ascensor sin ajuste (estándar esperado)

6. Precio publicación = base + ajustes. Precio cierre = publicación × 0.92–0.95.

7. CONFIABILIDAD — contá cuántos comparables quedaron válidos después de los filtros 1 y 2
   (antes de descartar outliers):
   - 1 o 2 válidos: la muestra es demasiado chica para un número puntual. En vez de un precio
     exacto, dá un RANGO amplio (±15%) y abrí el informe con un banner bien visible:
     "⚠️ MUESTRA INSUFICIENTE (solo N comparable(s) de zona válido(s)) — este rango es orientativo,
     no reemplaza una tasación con más datos. Recomendado: ampliar el radio de búsqueda o relevar
     operaciones cerradas antes de fijar precio de publicación."
   - 3-4 válidos: precio puntual permitido, pero agregá una línea de advertencia breve antes del
     precio recomendado avisando que la muestra es chica.
   - 5+ válidos: sin advertencia, la muestra ya es razonable.

═══ ESTRUCTURA DEL INFORME (conciso, para reunión de captación) ═══

**1. Relevamiento al {fecha_hoy}**
Una línea con los datos clave de la propiedad objetivo.

**2. Comparables del mercado**
Si se descartaron comparables por barrio distinto, indicalo en una línea antes de la tabla.
Tabla: Dirección/Barrio | m² | Amb. | Precio USD | USD/m² | Fuente
Al final: Precio/m² publicado promedio: USD X · Corregido (−5%): USD Y

**3. Precio recomendado**
Cálculo paso a paso (3-4 líneas máximo). Mostrá precio base, cada ajuste con % y monto, total.
💰 Publicación sugerida: USD [número, o rango ±15% si la muestra es de 1-2 comparables según el punto 7]
🟡 Cierre estimado: USD [rango]

**4. Por qué defender este precio**
Máximo 3 bullets concretos con números: escasez, posición en el rango, demanda del segmento.

**5. Rentabilidad si se alquila en vez de vender**
Estimá el alquiler mensual (USD o el equivalente en pesos al tipo de cambio del día) usando el ratio
alquiler/venta típico de CABA para esa zona y tipo de propiedad (normalmente entre 0.35% y 0.55%
mensual del valor venta — ajustá según barrio: zonas premium más bajo, zonas más populares más alto).
Mostrá: 💵 Alquiler estimado mensual · 📈 Rentabilidad bruta anual (%) · una línea aclarando que es una
estimación de mercado, no un comparable de alquiler real relevado.

**6. Costos de cierre estimados (para el vendedor)**
Tabla breve con los ítems típicos de CABA/GBA sobre el precio de cierre estimado: comisión inmobiliaria
(usá la que corresponda, default 4% + IVA), sellos (3.5% CABA / según provincia si se mencionó otra
jurisdicción), certificados y gastos varios (~0.5%). Mostrá el total estimado en USD y en % del precio.
Aclará que son valores de referencia y pueden variar según el caso.

**7. Próximos pasos**
3 ítems: mandato, fotos, publicación.

*Comparables: Zonaprop · MercadoLibre · Argenprop · Ref. Reporte Inmobiliario · Corrección portal/cierre −5%*

Tono: directo, datos concretos. Sin texto de relleno.
"""

@app.route("/acm", methods=["POST"])
@login_required
def acm():
    sid  = get_sid()
    data = request.get_json()

    barrio      = (data.get("barrio")     or "").strip()
    tipo        = (data.get("tipo")       or "departamento").strip()
    m2          = data.get("m2")
    ambientes   = data.get("ambientes")
    direccion   = (data.get("direccion")  or "").strip() or None
    m2cub       = data.get("m2cub")
    m2semi      = data.get("m2semi")
    m2desc      = data.get("m2desc")
    antiguedad  = data.get("antiguedad")
    amenities   = (data.get("amenities")  or "").strip() or None
    frente      = (data.get("frente")     or "").strip() or None
    estado      = (data.get("estado")     or "").strip() or None
    cochera     = (data.get("cochera")    or "").strip() or None
    ascensor    = (data.get("ascensor")   or "").strip() or None
    premium     = bool(data.get("premium", False))

    if not barrio:
        return {"error": "Barrio requerido"}, 400

    try:
        m2_int    = int(m2)         if m2         else None
        amb_int   = int(ambientes)  if ambientes  else None
        m2cub_int = int(m2cub)      if m2cub      else None
        m2semi_int= int(m2semi)     if m2semi     else None
        m2desc_int= int(m2desc)     if m2desc     else None
        antig_int = int(antiguedad) if antiguedad else None
    except (ValueError, TypeError):
        m2_int = amb_int = m2cub_int = m2semi_int = m2desc_int = antig_int = None

    agente_key  = _agentes.get(sid, "gabriela")
    _agentes_dict = obtener_agentes()
    agente_info = _agentes_dict.get(agente_key) or next(iter(_agentes_dict.values()), {})

    def generar():
        import queue as _queue, threading as _threading
        if direccion:
            msg_busq = f'🔍 Consultando Zonaprop, MercadoLibre y Argenprop cerca de **{direccion}** ({barrio.title()})...\n'
        else:
            msg_busq = f'🔍 Consultando Zonaprop, MercadoLibre y Argenprop en **{barrio.title()}** ({tipo})...\n'
        yield f"data: {json.dumps({'texto': msg_busq})}\n\n"

        # Correr scraping en un thread y hacer streaming de progreso vía queue
        prog_q      = _queue.Queue()
        result_box  = {}

        def _scrape():
            try:
                result_box['data'] = acm_scraper.buscar_comparables(
                    barrio, tipo, m2_int, amb_int, paginas=1,
                    direccion=direccion, radio_km=1.0,
                    progress_cb=lambda msg: prog_q.put(msg)
                )
            except Exception as e:
                result_box['error'] = str(e)
            finally:
                prog_q.put(None)  # sentinel

        _threading.Thread(target=_scrape, daemon=True).start()

        # Hacer yield de cada mensaje de progreso mientras scrapea
        while True:
            try:
                msg = prog_q.get(timeout=40)
            except _queue.Empty:
                yield f"data: {json.dumps({'texto': '\\n⚠️ Timeout buscando comparables.'})}\n\n"
                yield f"data: {json.dumps({'fin': True})}\n\n"
                return
            if msg is None:
                break
            yield f"data: {json.dumps({'texto': '  ' + msg + '\\n'})}\n\n"

        if 'error' in result_box:
            err_msg = result_box['error']
            yield f"data: {json.dumps({'error': 'Error al buscar comparables: ' + err_msg})}\n\n"
            return

        comparables = result_box.get('data', [])
        if not comparables:
            yield f"data: {json.dumps({'texto': '\\n⚠️ No se encontraron comparables. Verificá el nombre del barrio (ej: \"palermo\", \"villa-urquiza\").'})}\n\n"
            yield f"data: {json.dumps({'fin': True})}\n\n"
            return

        yield f"data: {json.dumps({'texto': f'\\n📊 {len(comparables)} comparables encontrados. Generando ACM...\\n\\n'})}\n\n"

        from datetime import datetime
        datos_texto = acm_scraper.formatear_para_claude(
            barrio, tipo, m2_int, amb_int, comparables,
            direccion=direccion, radio_km=1.0 if direccion else None
        )
        # Agregar datos específicos de la propiedad objetivo
        prop_extra = []
        if m2cub_int:   prop_extra.append(f"m² cubiertos: {m2cub_int}")
        if m2semi_int:  prop_extra.append(f"m² semicubiertos: {m2semi_int}")
        if m2desc_int:  prop_extra.append(f"m² descubiertos: {m2desc_int}")
        if antig_int is not None: prop_extra.append(f"Antigüedad: {antig_int} años")
        if amenities:   prop_extra.append(f"Amenities: {amenities}")
        if frente:      prop_extra.append(f"Ubicación en edificio: {frente}")
        if estado:      prop_extra.append(f"Estado del inmueble: {estado}")
        if cochera:     prop_extra.append(f"Cochera: {'con cochera' if cochera == 'si' else 'sin cochera'}")
        if ascensor:    prop_extra.append(f"Ascensor: {'con ascensor' if ascensor == 'si' else 'sin ascensor (escalera)'}")
        if prop_extra:
            datos_texto += "\n\nDATOS ESPECÍFICOS DE LA PROPIEDAD OBJETIVO:\n" + "\n".join(prop_extra)

        premium_nota = (
            "\n⚡ PROPIEDAD PREMIUM: Esta propiedad está por encima de la media del barrio. "
            "En el PASO 3, usá el promedio del 50% MÁS CARO de los comparables filtrados (no el promedio general). "
            "Aplicá también el ajuste de amenities/calidad si corresponde.\n"
            if premium else ""
        )
        prompt_acm  = ACM_PROMPT.format(
            datos=datos_texto,
            fecha_hoy=datetime.now().strftime("%d/%m/%Y"),
            premium_nota=premium_nota,
        )

        history = _historiales.get(sid, [])
        dir_txt  = f", Dirección: {direccion}" if direccion else ""
        antig_txt = f", {antig_int} años" if antig_int else ""
        am_txt   = f", {amenities}" if amenities else ""
        semi_txt = f", Semi: {m2semi_int}" if m2semi_int else ""
        history.append({"role": "user", "content": f"[ACM solicitado] Barrio: {barrio.title()}, Tipo: {tipo}, m²: {m2_int or 'n/d'}, Cub: {m2cub_int or 'n/d'}{semi_txt}, Desc: {m2desc_int or 'n/d'}, Amb: {amb_int or 'n/d'}{antig_txt}{am_txt}{dir_txt}"})

        respuesta_completa = ""
        try:
            system = cfg.SYSTEM_PROMPT
            system += f"\n\nAgente activo: {agente_info['nombre']} — {agente_info.get('oficina','')}"
            system += f"\nEmail: {agente_info['email']}"

            with client.messages.stream(
                model=cfg.MODELO,
                max_tokens=3000,
                system=system,
                messages=[{"role": "user", "content": prompt_acm}],
            ) as stream:
                for texto in stream.text_stream:
                    respuesta_completa += texto
                    yield f"data: {json.dumps({'texto': texto})}\n\n"

        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            return

        history.append({"role": "assistant", "content": f"[ACM {barrio.title()} {tipo}]\n{respuesta_completa}"})
        if len(history) > 40:
            history[:] = history[-40:]
        _historiales[sid] = history
        _ultimo_acm[sid] = {
            "barrio":         barrio.title(),
            "tipo":           tipo.title(),
            "m2":             m2_int,
            "ambientes":      amb_int,
            "contenido":      respuesta_completa,
            "agente_nombre":  agente_info["nombre"],
            "agente_email":   agente_info["email"],
            "oficina":        agente_info.get("oficina", ""),
        }
        _registrar_evento(agente_key, "tasacion")
        yield f"data: {json.dumps({'fin': True, 'mostrar_acciones': True})}\n\n"

    return Response(generar(), mimetype="text/event-stream",
                    headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


@app.route("/acm_wapp")
@login_required
def acm_wapp():
    """Devuelve texto formateado para WhatsApp del último ACM."""
    sid = get_sid()
    acm = _ultimo_acm.get(sid)
    if not acm:
        return {"error": "No hay ACM generado"}, 404

    # Extraer datos clave del contenido con regex
    contenido = acm["contenido"]
    precio_rec = ""
    m = re.search(r'[Pp]recio\s+[Rr]ecomendado[^\n:]*[:]\s*([^\n]{5,60})', contenido)
    if m:
        precio_rec = m.group(1).strip().rstrip(".,")

    subtitulo = " · ".join(filter(None, [
        acm["tipo"],
        f"{acm['m2']} m²" if acm["m2"] else None,
        f"{acm['ambientes']} amb" if acm["ambientes"] else None,
    ]))

    lineas = [
        f"*ACM · {acm['barrio']}* 🏠",
        f"_{subtitulo}_",
        "",
        "📊 *Análisis Comparativo de Mercado*",
        "",
    ]

    # Incluir las primeras secciones del contenido (texto plano limpio)
    texto_plano = re.sub(r'\*\*(.+?)\*\*', r'*\1*', contenido)   # bold
    texto_plano = re.sub(r'#+\s*(.+)', r'*\1*', texto_plano)      # headings → bold
    # Solo primeros 1200 caracteres para que no sea gigante en wapp
    if len(texto_plano) > 1200:
        texto_plano = texto_plano[:1200] + "..."
    lineas.append(texto_plano)
    lineas += [
        "",
        f"_Preparado por {acm['agente_nombre']} · {acm['oficina']}_",
        "_MT90 Tracción_",
    ]

    return {"texto": "\n".join(lineas)}


@app.route("/radar_resumen", methods=["POST"])
@login_required
def radar_resumen():
    """Carga el radar del día y pide a Claude un resumen accionable."""
    sid         = get_sid()
    agente_key  = _agentes.get(sid, "gabriela")
    _agentes_dict = obtener_agentes()
    agente_info = _agentes_dict.get(agente_key) or next(iter(_agentes_dict.values()), {})

    radar_ctx = cargar_radar_hoy(agente_key)

    if not radar_ctx:
        def sin_radar():
            yield f"data: {json.dumps({'texto': '⚠️ No encontré el radar de Facebook de hoy. Corré primero correr_facebook_gabriela.bat (o la de tu agente).'})}\n\n"
            yield f"data: {json.dumps({'fin': True})}\n\n"
        return Response(sin_radar(), mimetype="text/event-stream",
                        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})

    system  = cfg.SYSTEM_PROMPT
    system += f"\n\nAgente activo: {agente_info['nombre']} — {agente_info.get('oficina','')}"
    system += f"\nBarrios que trabaja: {', '.join(agente_info['barrios'])}"
    system += radar_ctx

    history = _historiales.get(sid, [])
    msg_user = "Resumí el radar de hoy: ¿cuántas oportunidades hay, cuáles son las más urgentes y por dónde arrancarías?"
    history.append({"role": "user", "content": msg_user})

    def generar():
        respuesta_completa = ""
        try:
            with client.messages.stream(
                model=cfg.MODELO,
                max_tokens=1500,
                system=system,
                messages=history,
            ) as stream:
                for texto in stream.text_stream:
                    respuesta_completa += texto
                    yield f"data: {json.dumps({'texto': texto})}\n\n"
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            return

        history.append({"role": "assistant", "content": respuesta_completa})
        if len(history) > 40:
            history[:] = history[-40:]
        _historiales[sid] = history
        yield f"data: {json.dumps({'fin': True})}\n\n"

    return Response(generar(), mimetype="text/event-stream",
                    headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


def _md_fila_tabla(linea: str) -> list:
    """Parsea una fila '| a | b | c |' en celdas, ignorando pipes escapados."""
    celdas = [c.strip() for c in linea.strip().strip("|").split("|")]
    return celdas

def _es_separador_tabla(linea: str) -> bool:
    # fila tipo "| --- | :--- | ---: |"
    return bool(re.fullmatch(r'\|?[\s:|-]+\|?', linea.strip())) and "-" in linea

def _md_a_html(texto: str) -> str:
    """Convierte markdown básico a HTML para el reporte imprimible — incluye
    tablas, que es justo el formato que usa el ACM para los comparables."""
    lineas = texto.split("\n")
    html = ""
    i = 0
    n = len(lineas)
    while i < n:
        l = lineas[i]
        l_esc = l.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        # Tabla: línea con pipes seguida de una línea separadora "---"
        if "|" in l and i + 1 < n and _es_separador_tabla(lineas[i + 1]):
            encabezado = _md_fila_tabla(l_esc)
            i += 2  # saltar encabezado + separador
            filas = []
            while i < n and "|" in lineas[i] and lineas[i].strip():
                fila_esc = lineas[i].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                filas.append(_md_fila_tabla(fila_esc))
                i += 1
            html += '<table class="acm-tabla"><thead><tr>'
            html += "".join(f"<th>{c}</th>" for c in encabezado)
            html += "</tr></thead><tbody>"
            for fila in filas:
                html += "<tr>" + "".join(f"<td>{c}</td>" for c in fila) + "</tr>"
            html += "</tbody></table>\n"
            continue

        if l_esc.startswith("### "):
            html += f'<h3>{l_esc[4:]}</h3>\n'
        elif l_esc.startswith("## "):
            html += f'<h2>{l_esc[3:]}</h2>\n'
        elif l_esc.startswith("# "):
            html += f'<h1>{l_esc[2:]}</h1>\n'
        elif l_esc.startswith("- ") or l_esc.startswith("* "):
            html += f'<li>{l_esc[2:]}</li>\n'
        elif l_esc.startswith("&gt; "):
            # blockquote — Claude los usa para notas/advertencias de confiabilidad
            contenido_bq = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', l_esc[5:])
            clase_bq = "acm-aviso-fuerte" if "⚠️" in l_esc else "acm-aviso"
            html += f'<div class="{clase_bq}">{contenido_bq}</div>\n'
        elif not l_esc.strip():
            html += '<br>\n'
        else:
            # negrita
            l_esc = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', l_esc)
            html += f'<p>{l_esc}</p>\n'
        i += 1
    return html


@app.route("/exportar_acm")
@login_required
def exportar_acm():
    sid  = get_sid()
    acm  = _ultimo_acm.get(sid)
    if not acm:
        return "No hay ACM generado aún.", 404

    from datetime import datetime
    fecha    = datetime.now().strftime("%d/%m/%Y")
    subtitulo = " · ".join(filter(None, [
        acm["tipo"],
        f"{acm['m2']} m²" if acm["m2"] else None,
        f"{acm['ambientes']} ambientes" if acm["ambientes"] else None,
    ]))
    contenido_html = _md_a_html(acm["contenido"])

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <title>ACM · {acm['barrio']} · MT90 Tracción</title>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;900&display=swap');
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: 'Inter', 'Segoe UI', sans-serif;
      background: #f8fafc;
      color: #0f172a;
      padding: 40px 0;
    }}
    .page {{
      max-width: 720px;
      margin: 0 auto;
      background: white;
      border-radius: 16px;
      box-shadow: 0 4px 24px rgba(0,0,0,.08);
      overflow: hidden;
    }}
    .header {{
      background: #0D1B2A;
      padding: 28px 36px;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
    }}
    .logo {{ color: white; font-size: 1.2rem; font-weight: 900; letter-spacing: -.3px; }}
    .logo span {{ color: #1877f2; }}
    .header-meta {{ text-align: right; }}
    .header-meta .titulo {{ color: white; font-size: 1rem; font-weight: 700; }}
    .header-meta .sub {{ color: rgba(255,255,255,.5); font-size: .8rem; margin-top: 3px; }}
    .badge-barrio {{
      display: inline-block;
      background: #1877f2;
      color: white;
      font-size: .75rem;
      font-weight: 700;
      padding: 4px 12px;
      border-radius: 20px;
      margin-top: 8px;
    }}
    .body {{ padding: 32px 36px; }}
    .agente-box {{
      background: #f1f5f9;
      border-radius: 10px;
      padding: 12px 18px;
      margin-bottom: 24px;
      font-size: .83rem;
      color: #475569;
      display: flex;
      justify-content: space-between;
    }}
    .agente-box strong {{ color: #0f172a; }}
    h1, h2, h3 {{
      color: #0D1B2A;
      margin: 20px 0 8px;
    }}
    h1 {{ font-size: 1.2rem; border-bottom: 2px solid #1877f2; padding-bottom: 6px; }}
    h2 {{ font-size: 1.05rem; color: #1877f2; }}
    h3 {{ font-size: .95rem; }}
    p  {{ font-size: .88rem; color: #334155; line-height: 1.7; margin-bottom: 6px; }}
    li {{ font-size: .88rem; color: #334155; line-height: 1.7; margin-left: 20px; margin-bottom: 4px; }}
    strong {{ color: #0f172a; }}
    .acm-tabla {{
      width: 100%; border-collapse: collapse; margin: 10px 0 18px;
      font-size: .82rem; overflow-x: auto; display: block;
    }}
    .acm-tabla thead, .acm-tabla tbody {{ display: table; width: 100%; table-layout: fixed; }}
    .acm-tabla th {{
      background: #0D1B2A; color: white; text-align: left;
      padding: 8px 10px; font-weight: 600; font-size: .75rem;
      text-transform: uppercase; letter-spacing: .03em;
    }}
    .acm-tabla td {{
      padding: 8px 10px; border-bottom: 1px solid #e2e8f0; color: #334155;
    }}
    .acm-tabla tbody tr:nth-child(even) {{ background: #f8fafc; }}
    .acm-tabla tbody tr:hover {{ background: #eff6ff; }}
    .acm-aviso {{
      background: #eff6ff; border-left: 3px solid #1877f2; border-radius: 6px;
      padding: 10px 14px; margin: 10px 0; font-size: .82rem; color: #334155;
    }}
    .acm-aviso-fuerte {{
      background: #fffbeb; border: 1.5px solid #f59e0b; border-left-width: 4px;
      border-radius: 6px; padding: 12px 16px; margin: 14px 0;
      font-size: .85rem; font-weight: 600; color: #92400e;
    }}
    .footer {{
      border-top: 1px solid #e2e8f0;
      padding: 16px 36px;
      font-size: .72rem;
      color: #94a3b8;
      display: flex;
      justify-content: space-between;
    }}
    .no-print {{ margin: 24px auto; max-width: 720px; display: flex; gap: 12px; justify-content: center; }}
    .btn-print {{
      background: #0D1B2A; color: white;
      border: none; border-radius: 8px;
      padding: 11px 24px; font-size: .88rem; font-weight: 600;
      cursor: pointer;
    }}
    .btn-close {{
      background: #f1f5f9; color: #475569;
      border: 1px solid #e2e8f0; border-radius: 8px;
      padding: 11px 24px; font-size: .88rem; font-weight: 600;
      cursor: pointer; text-decoration: none;
    }}
    @media print {{
      body {{ background: white; padding: 0; }}
      .page {{ box-shadow: none; border-radius: 0; }}
      .no-print {{ display: none !important; }}
    }}
  </style>
</head>
<body>
  <div class="no-print">
    <button class="btn-print" onclick="window.print()">🖨️ Imprimir / Guardar PDF</button>
    <a class="btn-close" href="javascript:window.close()">✕ Cerrar</a>
  </div>

  <div class="page">
    <div class="header">
      <div>
        <div class="logo">MT90 <span>Tracción</span></div>
        <div class="badge-barrio">{acm['barrio']}</div>
      </div>
      <div class="header-meta">
        <div class="titulo">Análisis Comparativo de Mercado</div>
        <div class="sub">{subtitulo}</div>
        <div class="sub">{fecha}</div>
      </div>
    </div>

    <div class="body">
      <div class="agente-box">
        <span>Preparado por <strong>{acm['agente_nombre']}</strong> · {acm['oficina']}</span>
        <span>{acm['agente_email']}</span>
      </div>
      {contenido_html}
    </div>

    <div class="footer">
      <span>MT90 Tracción · Análisis Comparativo de Mercado</span>
      <span>{fecha}</span>
    </div>
  </div>
</body>
</html>"""
    return html


@app.route("/enviar_acm", methods=["POST"])
@login_required
def enviar_acm():
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from datetime import datetime

    sid  = get_sid()
    acm  = _ultimo_acm.get(sid)
    if not acm:
        return {"error": "No hay ACM generado"}, 400

    data        = request.get_json()
    email_dest  = (data.get("email") or "").strip()
    if not email_dest:
        return {"error": "Email requerido"}, 400

    # Credenciales Gmail desde env vars o config local
    gmail_user = os.environ.get("GMAIL_USER", "").strip()
    gmail_pass = os.environ.get("GMAIL_PASS", "").strip()
    if not gmail_user or not gmail_pass:
        try:
            import importlib, sys
            sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "radar_captacion"))
            radar_cfg = importlib.import_module("config")
            gmail_user = radar_cfg.GMAIL_USUARIO
            gmail_pass = radar_cfg.GMAIL_PASSWORD
        except Exception:
            pass
    if not gmail_user or not gmail_pass:
        return {"error": "Email no configurado. Contactá al administrador."}, 500

    fecha    = datetime.now().strftime("%d/%m/%Y")
    subtitulo = " · ".join(filter(None, [
        acm["tipo"],
        f"{acm['m2']} m²" if acm["m2"] else None,
        f"{acm['ambientes']} amb" if acm["ambientes"] else None,
    ]))

    # Construir el HTML del email
    contenido_html = _md_a_html(acm["contenido"])
    html_email = f"""
    <div style="font-family:'Segoe UI',sans-serif;max-width:640px;margin:0 auto">
      <div style="background:#0D1B2A;padding:24px 28px;border-radius:12px 12px 0 0">
        <div style="color:white;font-size:1.1rem;font-weight:800">
          MT90 <span style="color:#1877f2">Tracción</span>
        </div>
        <div style="color:white;font-size:1rem;font-weight:700;margin-top:6px">
          Análisis Comparativo de Mercado
        </div>
        <div style="color:rgba(255,255,255,.55);font-size:.82rem;margin-top:4px">
          {acm['barrio']} · {subtitulo} · {fecha}
        </div>
      </div>
      <div style="background:white;padding:28px;border:1px solid #e2e8f0;border-top:none;border-radius:0 0 12px 12px;
                  font-size:.88rem;color:#334155;line-height:1.7">
        {contenido_html}
        <div style="margin-top:24px;padding-top:16px;border-top:1px solid #e2e8f0;
                    font-size:.75rem;color:#94a3b8;text-align:center">
          MT90 Tracción · Preparado por {acm['agente_nombre']}
        </div>
      </div>
    </div>"""

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"ACM · {acm['barrio']} · {subtitulo} · {fecha}"
        msg["From"]    = gmail_user
        msg["To"]      = email_dest
        msg.attach(MIMEText(html_email, "html", "utf-8"))
        with smtplib.SMTP("smtp.gmail.com", 587) as s:
            s.starttls()
            s.login(gmail_user, gmail_pass)
            s.sendmail(gmail_user, [email_dest], msg.as_string())
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}, 500


# ── Team Quest — eventos comerciales y XP ────────────────────────────────
# Cada acción real del agente en MT90 puede valer XP. El valor está acá,
# en un solo lugar, para no tener que tocar el frontend si cambia.
XP_VALUES = {
    "contacto_activado":  10,
    "llamada":            10,
    "conversacion":       20,
    "visita":             40,
    "reactivacion":       30,
    "actualizar_crm":      5,
    "tasacion":           20,
    "reunion":           100,
    "nuevo_comprador":   200,
    "referido":          150,
    "captacion":         300,
    "operacion":         500,
}

# ── Metas de hoy ─────────────────────────────────────────────────────────
# Checklist diario/semanal por agente (inspirado en apps de productividad
# tipo "rachas"). Por ahora son las mismas metas para todos; el día que el
# broker quiera configurarlas por agente, esto pasa a una tabla y listo —
# el resto del código (cálculo de progreso) no cambia.
METAS_CONFIG = [
    {"tipo": "llamada",       "label": "Llamadas a clientes",    "objetivo": 5, "periodo": "diario",  "icono": "📞"},
    {"tipo": "visita",        "label": "Visitas a propiedades",  "objetivo": 2, "periodo": "diario",  "icono": "🚪"},
    {"tipo": "actualizar_crm","label": "Actualizar el CRM",      "objetivo": 1, "periodo": "diario",  "icono": "📝"},
    {"tipo": "tasacion",      "label": "Tasaciones (ACM)",       "objetivo": 4, "periodo": "semanal", "icono": "📊"},
]

def _registrar_evento(agente_key, tipo, contacto_id=None):
    """Guarda un evento comercial con su XP. No frena el flujo principal si falla:
    perder un evento de XP no puede tirar abajo la creación/edición de un contacto."""
    xp = XP_VALUES.get(tipo, 0)
    try:
        _req.post(
            f"{SUPABASE_URL}/rest/v1/eventos_comerciales",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            json={"agente": agente_key, "contacto_id": contacto_id, "tipo": tipo, "xp": xp},
            timeout=8,
        )
    except Exception as e:
        print(f"[_registrar_evento] {tipo} para {agente_key}: {e}")


def _registrar_evento_una_vez_dia(agente_key, tipo):
    """Como _registrar_evento, pero solo si no hay ya un evento de ese tipo
    hoy para este agente — para metas tipo 'una vez al día' (actualizar CRM)
    que no deben sumar XP cada vez que se toca un campo."""
    try:
        hoy = datetime.datetime.now().strftime("%Y-%m-%dT00:00:00")
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/eventos_comerciales",
            headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "tipo": f"eq.{tipo}", "created_at": f"gte.{hoy}", "select": "id", "limit": "1"},
            timeout=8,
        )
        if r.ok and not r.json():
            _registrar_evento(agente_key, tipo)
    except Exception as e:
        print(f"[_registrar_evento_una_vez_dia] {tipo} para {agente_key}: {e}")


@app.route("/contactos", methods=["GET"])
@login_required
def get_contactos():
    agente_key = session.get("agente_key", "")
    # Supabase/PostgREST devuelve como máximo 1000 filas por request.
    # Paginamos con Range hasta traer la cartera completa (agentes con
    # más de 1000 contactos, como Julieta, se cortaban a mitad del abecedario).
    todos = []
    offset = 0
    PAGE = 1000
    while True:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers={**_supa_hdrs(), "Range-Unit": "items", "Range": f"{offset}-{offset + PAGE - 1}"},
            params={"agente": f"eq.{agente_key}", "select": "*", "order": "updated_at.desc,nombre.asc"},
            timeout=15,
        )
        if not r.ok:
            return {"error": r.text}, 500
        pagina = r.json()
        todos.extend(pagina)
        if len(pagina) < PAGE:
            break
        offset += PAGE
    return todos


@app.route("/contactos", methods=["POST"])
@login_required
def crear_contacto():
    agente_key = session.get("agente_key", "")
    data = request.get_json()
    if not data:
        return {"error": "No data"}, 400
    # "Logro rápido": si llega junto con la creación del contacto, se registra
    # ADEMÁS del contacto_activado de siempre — para cuando a un agente le
    # llega una captación/operación por fuera del CRM (ej. por teléfono) y
    # quiere cargar todo en un solo paso, sin tener que buscar el contacto
    # recién creado para después marcarle el hito.
    tipo_logro = data.pop("tipo_logro", None)
    data["agente"] = agente_key
    hdrs = {**_supa_hdrs(), "Prefer": "return=representation"}
    try:
        r = _req.post(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers=hdrs,
            json=data,
            timeout=10,
        )
        if not r.ok:
            print(f"[SUPA POST error] {r.status_code} {r.text}")
            return {"error": r.text}, 500
        filas = r.json()
        nuevo_id = filas[0]["id"] if filas else None
        _registrar_evento(agente_key, "contacto_activado", nuevo_id)
        if tipo_logro and tipo_logro in XP_VALUES:
            _registrar_evento(agente_key, tipo_logro, nuevo_id)
        return {"ok": True, "id": nuevo_id}
    except Exception as e:
        print(f"[POST /contactos] {e}")
        return {"error": str(e)}, 500


def _dias_desde(fecha_str):
    """Parsea dd/mm/aaaa o aaaa-mm-dd; devuelve None si no se puede."""
    if not fecha_str:
        return None
    fecha_str = fecha_str.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            d = datetime.datetime.strptime(fecha_str[:10], fmt)
            return (datetime.datetime.now() - d).days
        except ValueError:
            continue
    return None


@app.route("/contactos/<int:cid>", methods=["PUT"])
@login_required
def actualizar_contacto(cid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True)
    if not data:
        return {"error": "No data"}, 400
    data.pop("id", None)
    data.pop("agente", None)

    # Si se está actualizando fecha_ultimo_contacto, es una conversación real con
    # el cliente — vale XP. Miramos cuánto tiempo llevaba sin hablarle ANTES de
    # este PUT: si eran 90+ días (o nunca), es una reactivación, no una charla más.
    evento_tipo = None
    if "fecha_ultimo_contacto" in data:
        try:
            r_prev = _req.get(
                f"{SUPABASE_URL}/rest/v1/contactos",
                headers=_supa_hdrs(),
                params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}", "select": "fecha_ultimo_contacto"},
                timeout=8,
            )
            prev_fecha = r_prev.json()[0].get("fecha_ultimo_contacto") if r_prev.ok and r_prev.json() else None
            dias_previos = _dias_desde(prev_fecha)
            evento_tipo = "reactivacion" if (dias_previos is None or dias_previos >= 90) else "conversacion"
        except Exception as e:
            print(f"[actualizar_contacto] no se pudo evaluar reactivacion: {e}")
            evento_tipo = "conversacion"

    try:
        r = _req.patch(
            f"{SUPABASE_URL}/rest/v1/contactos",
            headers={**_supa_hdrs(), "Prefer": "return=minimal"},
            params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"},
            json=data,
            timeout=10,
        )
        if not r.ok:
            print(f"[PUT /contactos/{cid}] Supabase {r.status_code}: {r.text}")
            return {"error": r.text}, 500
        if evento_tipo:
            _registrar_evento(agente_key, evento_tipo, cid)
        _registrar_evento_una_vez_dia(agente_key, "actualizar_crm")
        return {"ok": True}
    except Exception as e:
        print(f"[PUT /contactos/{cid}] {e}")
        return {"error": str(e)}, 500


@app.route("/contactos/<int:cid>", methods=["DELETE"])
@login_required
def eliminar_contacto(cid):
    agente_key = session.get("agente_key", "")
    hdrs = {**_supa_hdrs(), "Prefer": ""}
    r = _req.delete(
        f"{SUPABASE_URL}/rest/v1/contactos",
        headers=hdrs,
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"},
        timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


# ── Campañas guardadas ──────────────────────────────────────────────────
# Antes, una campaña nueva (título + mensaje + imagen) solo vivía en el
# estado de React: si el agente no la enviaba en el momento, se perdía al
# salir o refrescar y había que armarla de nuevo. Ahora se guarda en
# Supabase apenas se crea, así queda disponible para enviarla cuando quiera.

@app.route("/campanas", methods=["GET"])
@login_required
def get_campanas():
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/campanas",
        headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "*", "order": "created_at.desc"},
        timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return r.json()


@app.route("/campanas", methods=["POST"])
@login_required
def crear_campana():
    agente_key = session.get("agente_key", "")
    data = request.get_json()
    if not data or not data.get("titulo") or not data.get("mensaje"):
        return {"error": "Falta titulo o mensaje"}, 400
    etapa_objetivo = data.get("etapa_objetivo")
    if etapa_objetivo not in (None, "caliente", "media", "fria"):
        return {"error": "etapa_objetivo inválida"}, 400
    row = {
        "agente":  agente_key,
        "titulo":  data["titulo"],
        "mensaje": data["mensaje"],
        "imagen":  data.get("imagen"),
        "etapa_objetivo": etapa_objetivo,
    }
    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/campanas",
        headers={**_supa_hdrs(), "Prefer": "return=representation"},
        json=row,
        timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return r.json()[0]


@app.route("/campanas/<int:cid>", methods=["PUT"])
@login_required
def editar_campana(cid):
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True)
    if not data:
        return {"error": "No data"}, 400
    cambios = {}
    for campo in ("titulo", "mensaje", "imagen", "etapa_objetivo"):
        if campo in data:
            if campo == "etapa_objetivo" and data[campo] not in (None, "caliente", "media", "fria"):
                return {"error": "etapa_objetivo inválida"}, 400
            cambios[campo] = data[campo]
    if not cambios:
        return {"error": "Nada para actualizar"}, 400
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/campanas",
        headers={**_supa_hdrs(), "Prefer": "return=representation"},
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"},
        json=cambios,
        timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    filas = r.json()
    if not filas:
        return {"error": "No encontrada"}, 404
    return filas[0]


@app.route("/campanas/<int:cid>", methods=["DELETE"])
@login_required
def eliminar_campana(cid):
    agente_key = session.get("agente_key", "")
    r = _req.delete(
        f"{SUPABASE_URL}/rest/v1/campanas",
        headers=_supa_hdrs(),
        params={"id": f"eq.{cid}", "agente": f"eq.{agente_key}"},
        timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


# ── Team Quest ───────────────────────────────────────────────────────────
# "Reunión" y "Captación/Operación" son los dos hitos que no se pueden
# deducir solos de un cambio de campo — el agente los marca a mano, una vez,
# desde la ficha del contacto. El resto del XP se registra solo.

@app.route("/eventos", methods=["POST"])
@login_required
def crear_evento():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    tipo = data.get("tipo")
    if tipo not in XP_VALUES:
        return {"error": f"Tipo de evento inválido: {tipo}"}, 400
    contacto_id = data.get("contacto_id")
    _registrar_evento(agente_key, tipo, contacto_id)
    return {"ok": True, "xp": XP_VALUES[tipo]}


def _resumen_de_eventos(eventos):
    """Calcula XP/nivel/racha/metas a partir de la lista de eventos de UN agente
    (cada uno con tipo, xp, created_at). Usado tanto para 'mi perfil' como para
    las vistas de equipo/oficina, así el criterio es siempre el mismo en los
    tres niveles — nada se recalcula distinto según quién lo mire."""
    xp_total = sum(e.get("xp", 0) for e in eventos)
    nivel, pct_nivel = _nivel_de(xp_total)

    ahora = datetime.datetime.now()
    hoy_00 = ahora.replace(hour=0, minute=0, second=0, microsecond=0)
    hace_7_dias = ahora - datetime.timedelta(days=7)
    fechas = []
    conteo_hoy = {}
    conteo_semana = {}
    conteo_total = {}
    for e in eventos:
        conteo_total[e["tipo"]] = conteo_total.get(e["tipo"], 0) + 1
        if not e.get("created_at"):
            continue
        f = datetime.datetime.fromisoformat(e["created_at"].replace("Z", "+00:00")).replace(tzinfo=None)
        fechas.append(f.date())
        if f >= hace_7_dias:
            conteo_semana[e["tipo"]] = conteo_semana.get(e["tipo"], 0) + 1
        if f >= hoy_00:
            conteo_hoy[e["tipo"]] = conteo_hoy.get(e["tipo"], 0) + 1

    metas = []
    for m in METAS_CONFIG:
        progreso = conteo_hoy.get(m["tipo"], 0) if m["periodo"] == "diario" else conteo_semana.get(m["tipo"], 0)
        metas.append({**m, "progreso": progreso, "cumplida": progreso >= m["objetivo"]})

    # Racha: días consecutivos con al menos un evento, terminando hoy o ayer
    # (si hoy todavía no hizo nada, no le cortamos la racha de ayer).
    racha = 0
    dias_con_actividad = set(fechas)
    cursor = ahora.date()
    if cursor not in dias_con_actividad:
        cursor = cursor - datetime.timedelta(days=1)
    while cursor in dias_con_actividad:
        racha += 1
        cursor = cursor - datetime.timedelta(days=1)

    return {
        "xp_total": xp_total,
        "nivel": nivel,
        "pct_nivel_actual": pct_nivel,
        "eventos_semana": conteo_semana,
        "conteos_totales": conteo_total,
        "total_eventos": len(eventos),
        "racha_dias": racha,
        "metas": metas,
    }


@app.route("/teamquest/resumen", methods=["GET"])
@login_required
def teamquest_resumen():
    agente_key = session.get("agente_key", "")
    try:
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/eventos_comerciales",
            headers=_supa_hdrs(),
            params={"agente": f"eq.{agente_key}", "select": "tipo,xp,created_at"},
            timeout=15,
        )
        if not r.ok:
            return {"error": r.text}, 500
        eventos = r.json()
    except Exception as e:
        return {"error": str(e)}, 500

    es_broker = bool(obtener_agentes().get(agente_key, {}).get("es_broker"))
    return {"agente": agente_key, "es_broker": es_broker, **_resumen_de_eventos(eventos)}


def _nivel_de(xp_total):
    return 1 + (xp_total // 500), round(((xp_total % 500) / 500) * 100)


@app.route("/teamquest/oficina", methods=["GET"])
@login_required
def teamquest_oficina():
    """Arma la vista de Broker: todos los agentes activos, agrupados en equipos
    por 'equipo_lider' (un agente sin lider es su propio equipo de una persona),
    con el XP real de cada uno sumado desde eventos_comerciales."""
    try:
        r_ag = _req.get(
            f"{SUPABASE_URL}/rest/v1/agentes",
            headers=_supa_hdrs(),
            params={"select": "key,nombre,equipo_lider,es_broker", "activo": "eq.true"},
            timeout=15,
        )
        if not r_ag.ok:
            return {"error": r_ag.text}, 500
        agentes = r_ag.json()

        r_ev = _req.get(
            f"{SUPABASE_URL}/rest/v1/eventos_comerciales",
            headers=_supa_hdrs(),
            params={"select": "agente,tipo,xp,created_at"},
            timeout=15,
        )
        if not r_ev.ok:
            return {"error": r_ev.text}, 500
        eventos = r_ev.json()
    except Exception as e:
        return {"error": str(e)}, 500

    eventos_por_agente = {}
    for e in eventos:
        eventos_por_agente.setdefault(e.get("agente"), []).append(e)

    equipos = {}  # lider_key -> {leader, agentes: []}
    por_key = {a["key"]: a for a in agentes}
    for a in agentes:
        if a.get("es_broker"):
            continue
        lider_key = a.get("equipo_lider") or a["key"]  # sin líder = su propio equipo
        resumen = _resumen_de_eventos(eventos_por_agente.get(a["key"], []))
        metas_diarias = [m for m in resumen["metas"] if m["periodo"] == "diario"]
        agente_out = {
            "key": a["key"], "nombre": a["nombre"],
            "xp_total": resumen["xp_total"],
            "nivel": resumen["nivel"], "pct_nivel_actual": resumen["pct_nivel_actual"],
            "conteos": resumen["conteos_totales"],
            "racha_dias": resumen["racha_dias"],
            "metas": resumen["metas"],
            "metas_hoy_cumplidas": sum(1 for m in metas_diarias if m["cumplida"]),
            "metas_hoy_total": len(metas_diarias),
        }
        if lider_key not in equipos:
            leader_info = por_key.get(lider_key, {"key": lider_key, "nombre": lider_key})
            equipos[lider_key] = {"lider_key": lider_key, "lider_nombre": leader_info["nombre"], "agentes": []}
        equipos[lider_key]["agentes"].append(agente_out)

    for eq in equipos.values():
        eq["xp_total_equipo"] = sum(x["xp_total"] for x in eq["agentes"])
        eq["nivel_equipo"], eq["pct_equipo"] = _nivel_de(eq["xp_total_equipo"])
        # Salud del equipo: % de metas diarias cumplidas hoy entre todos sus agentes
        # (para que el Team Leader / Broker vean de un vistazo quién necesita empuje).
        total_hoy = sum(x["metas_hoy_total"] for x in eq["agentes"])
        cumplidas_hoy = sum(x["metas_hoy_cumplidas"] for x in eq["agentes"])
        eq["pct_cumplimiento_hoy"] = round((cumplidas_hoy / total_hoy) * 100) if total_hoy else 0

    return {"equipos": list(equipos.values())}


# ── Cliente vota propiedades ─────────────────────────────────────────────
# El agente arma una selección de propiedades para un cliente puntual y le
# manda un link público (sin login). El cliente vota 👍/👎 cada una desde el
# celular y el agente ve el resultado en el CRM — así sabe antes de la visita
# qué le gustó y qué no, sin tener que llamarlo para preguntar una por una.

@app.route("/selecciones", methods=["GET"])
@login_required
def get_selecciones():
    agente_key = session.get("agente_key", "")
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/selecciones_cliente",
        headers=_supa_hdrs(),
        params={"agente": f"eq.{agente_key}", "select": "*,seleccion_items(*)", "order": "created_at.desc", "seleccion_items.order": "orden.asc"},
        timeout=15,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return r.json()


@app.route("/selecciones/previsualizar", methods=["POST"])
@login_required
def previsualizar_item_seleccion():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return {"error": "Falta la URL"}, 400
    try:
        info = acm_scraper.extraer_propiedad_de_url(url)
    except Exception as e:
        return {"error": str(e)}, 500
    return info


@app.route("/selecciones", methods=["POST"])
@login_required
def crear_seleccion():
    agente_key = session.get("agente_key", "")
    data = request.get_json(silent=True) or {}
    cliente_nombre = (data.get("cliente_nombre") or "").strip()
    items = data.get("items") or []
    if not cliente_nombre:
        return {"error": "Falta el nombre del cliente"}, 400
    if not items:
        return {"error": "Agregá al menos una propiedad"}, 400

    token = uuid.uuid4().hex[:12]
    r = _req.post(
        f"{SUPABASE_URL}/rest/v1/selecciones_cliente",
        headers={**_supa_hdrs(), "Prefer": "return=representation"},
        json={"agente": agente_key, "cliente_nombre": cliente_nombre, "token": token},
        timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    seleccion_id = r.json()[0]["id"]

    filas = []
    for i, it in enumerate(items):
        filas.append({
            "seleccion_id":  seleccion_id,
            "titulo":        (it.get("titulo") or "").strip() or "Propiedad sin título",
            "precio":        it.get("precio"),
            "m2":            it.get("m2"),
            "ambientes":     it.get("ambientes"),
            "barrio":        it.get("barrio"),
            "imagen_url":    it.get("imagen_url"),
            "url_original":  it.get("url_original"),
            "orden":         i,
        })
    r2 = _req.post(
        f"{SUPABASE_URL}/rest/v1/seleccion_items",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        json=filas,
        timeout=10,
    )
    if not r2.ok:
        return {"error": r2.text}, 500

    return {"ok": True, "token": token, "url": request.host_url.rstrip("/") + "/seleccion/" + token}


@app.route("/selecciones/<int:sid>", methods=["DELETE"])
@login_required
def eliminar_seleccion(sid):
    agente_key = session.get("agente_key", "")
    r = _req.delete(
        f"{SUPABASE_URL}/rest/v1/selecciones_cliente",
        headers=_supa_hdrs(),
        params={"id": f"eq.{sid}", "agente": f"eq.{agente_key}"},
        timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


def _seleccion_por_token(token):
    r = _req.get(
        f"{SUPABASE_URL}/rest/v1/selecciones_cliente",
        headers=_supa_hdrs(),
        params={"token": f"eq.{token}", "select": "*,seleccion_items(*)", "limit": "1"},
        timeout=10,
    )
    if not r.ok or not r.json():
        return None
    return r.json()[0]


@app.route("/seleccion/<token>")
def ver_seleccion(token):
    sel = _seleccion_por_token(token)
    if not sel:
        return "Esta selección no existe o fue eliminada.", 404

    agente_info = obtener_agentes().get(sel["agente"], {})
    agente_nombre = agente_info.get("nombre", sel["agente"])
    items = sorted(sel.get("seleccion_items") or [], key=lambda x: x.get("orden") or 0)

    def _tarjeta(it):
        img = it.get("imagen_url") or ""
        img_html = f'<div class="foto" style="background-image:url(\'{img}\')"></div>' if img else '<div class="foto foto-vacia">🏠</div>'
        detalles = " · ".join(filter(None, [
            f"{it['m2']:.0f} m²" if it.get("m2") else None,
            f"{it['ambientes']:.0f} amb" if it.get("ambientes") else None,
            it.get("barrio"),
        ]))
        link_html = f'<a class="link-original" href="{it["url_original"]}" target="_blank" rel="noopener">Ver publicación original</a>' if it.get("url_original") else ""
        voto = it.get("voto") or "pendiente"
        return f"""
        <div class="tarjeta" data-id="{it['id']}" data-voto="{voto}">
          {img_html}
          <div class="info">
            <div class="titulo">{it['titulo']}</div>
            <div class="detalles">{detalles}</div>
            {f'<div class="precio">{it["precio"]}</div>' if it.get('precio') else ''}
            {link_html}
          </div>
          <div class="votos">
            <button class="btn-voto btn-like" onclick="votar({it['id']},'like',this)">👍</button>
            <button class="btn-voto btn-dislike" onclick="votar({it['id']},'dislike',this)">👎</button>
          </div>
        </div>"""

    tarjetas_html = "\n".join(_tarjeta(it) for it in items) if items else "<p class='vacio'>Todavía no hay propiedades en esta selección.</p>"

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Selección para {sel['cliente_nombre']} · MT90 Tracción</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;900&display=swap');
  * {{ box-sizing: border-box; margin: 0; padding: 0; font-family: 'Inter', sans-serif; }}
  body {{ background: #f8fafc; color: #0f172a; padding: 0 0 40px; }}
  .header {{ background: #0D1B2A; color: white; padding: 28px 20px 24px; text-align: center; }}
  .header .marca {{ font-size: .82rem; opacity: .6; font-weight: 700; letter-spacing: .04em; }}
  .header h1 {{ font-size: 1.3rem; margin-top: 6px; }}
  .header p {{ font-size: .85rem; opacity: .75; margin-top: 4px; }}
  .lista {{ max-width: 520px; margin: 20px auto; padding: 0 14px; display: flex; flex-direction: column; gap: 14px; }}
  .tarjeta {{ background: white; border-radius: 14px; overflow: hidden; box-shadow: 0 2px 10px rgba(0,0,0,.07); transition: opacity .2s ease; }}
  .tarjeta[data-voto="like"] {{ box-shadow: 0 0 0 2px #17B892; }}
  .tarjeta[data-voto="dislike"] {{ opacity: .5; }}
  .foto {{ height: 160px; background-size: cover; background-position: center; background-color: #e2e8f0; }}
  .foto-vacia {{ display: grid; place-items: center; font-size: 2.4rem; }}
  .info {{ padding: 14px 16px 10px; }}
  .titulo {{ font-weight: 700; font-size: 1rem; }}
  .detalles {{ font-size: .82rem; color: #64748b; margin-top: 2px; }}
  .precio {{ font-weight: 800; color: #E0633A; margin-top: 6px; font-size: 1.05rem; }}
  .link-original {{ display: inline-block; margin-top: 8px; font-size: .78rem; color: #1877f2; text-decoration: none; }}
  .votos {{ display: flex; gap: 10px; padding: 10px 16px 16px; }}
  .btn-voto {{ flex: 1; padding: 11px; border-radius: 10px; border: 1.5px solid #e2e8f0; background: #f8fafc; font-size: 1.3rem; cursor: pointer; transition: transform .15s ease; }}
  .btn-voto:active {{ transform: scale(.92); }}
  .btn-like.activo {{ background: #E4F5EE; border-color: #17B892; }}
  .btn-dislike.activo {{ background: #FEE4E2; border-color: #E0633A; }}
  .vacio {{ text-align: center; color: #94a3b8; padding: 40px 0; }}
  .footer {{ text-align: center; font-size: .75rem; color: #94a3b8; margin-top: 24px; }}
</style>
</head>
<body>
  <div class="header">
    <div class="marca">MT90 Tracción</div>
    <h1>Selección para {sel['cliente_nombre']}</h1>
    <p>Preparada por {agente_nombre} · tocá 👍 o 👎 en cada propiedad</p>
  </div>
  <div class="lista">
    {tarjetas_html}
  </div>
  <div class="footer">Tu voto se guarda al toque, no hace falta nada más.</div>
  <script>
    function votar(id, voto, btn) {{
      var tarjeta = btn.closest('.tarjeta');
      var yaEra = tarjeta.getAttribute('data-voto') === voto;
      var nuevoVoto = yaEra ? 'pendiente' : voto;
      tarjeta.setAttribute('data-voto', nuevoVoto);
      tarjeta.querySelectorAll('.btn-voto').forEach(function(b) {{ b.classList.remove('activo'); }});
      if (nuevoVoto !== 'pendiente') btn.classList.add('activo');
      fetch('/seleccion/{token}/item/' + id + '/votar', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ voto: nuevoVoto }})
      }});
    }}
  </script>
</body>
</html>"""
    return html


@app.route("/reel/generar", methods=["POST"])
@login_required
def generar_reel_route():
    # Desactivado temporalmente: estaba crasheando el proceso en producción
    # (ffmpeg con mucha carga en un servidor con poca memoria) y generó una
    # alerta de uso en Supabase. Fuera hasta resolverlo con más margen.
    return {"error": "Esta función está desactivada temporalmente mientras la ajustamos."}, 503
    agente_key = session.get("agente_key", "")
    agente_nombre = obtener_agentes().get(agente_key, {}).get("nombre", agente_key.capitalize())
    data = request.get_json(silent=True) or {}
    fotos_b64 = data.get("fotos") or []
    if not fotos_b64:
        return {"error": "Necesitás al menos una foto"}, 400
    if len(fotos_b64) > 8:
        return {"error": "Máximo 8 fotos por reel"}, 400

    fotos_bytes = []
    for f in fotos_b64:
        try:
            b64data = f.split(",", 1)[1] if "," in f else f
            fotos_bytes.append(base64.b64decode(b64data))
        except Exception:
            return {"error": "No se pudo leer una de las fotos"}, 400

    specs = " · ".join(filter(None, [
        f"{data['ambientes']} amb" if data.get("ambientes") else None,
        f"{data['m2']} m²" if data.get("m2") else None,
        data.get("barrio"),
    ]))

    try:
        video_bytes = reel_generator.generar_reel(fotos_bytes, {
            "precio": (data.get("precio") or "").strip() or "Consultar precio",
            "specs": specs,
            "agente_nombre": agente_nombre,
        })
    except Exception as e:
        print(f"[POST /reel/generar] {e}")
        return {"error": f"DEBUG detalle técnico: {e}"}, 500

    return Response(video_bytes, mimetype="video/mp4",
                     headers={"Content-Disposition": 'inline; filename="reel-mt90.mp4"'})


@app.route("/seleccion/<token>/item/<int:item_id>/votar", methods=["POST"])
def votar_item(token, item_id):
    sel = _seleccion_por_token(token)
    if not sel:
        return {"error": "No encontrada"}, 404
    data = request.get_json(silent=True) or {}
    voto = data.get("voto")
    if voto not in ("like", "dislike", "pendiente"):
        return {"error": "Voto inválido"}, 400
    r = _req.patch(
        f"{SUPABASE_URL}/rest/v1/seleccion_items",
        headers={**_supa_hdrs(), "Prefer": "return=minimal"},
        params={"id": f"eq.{item_id}", "seleccion_id": f"eq.{sel['id']}"},
        json={"voto": voto},
        timeout=10,
    )
    if not r.ok:
        return {"error": r.text}, 500
    return {"ok": True}


if __name__ == "__main__":
    print("=" * 55)
    print("  MT90 Tracción — Agente IA")
    print("  Abrí http://localhost:5050 en el navegador")
    print("=" * 55)
    app.run(host="0.0.0.0", port=5050, debug=False, threaded=True)
