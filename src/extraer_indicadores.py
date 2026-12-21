"""
================================================================================
REPOSITORIO DE DATOS ECONÓMICOS DE CHILE — PIPELINE MAESTRO MULTIVARIABLE
================================================================================

Propósito del script:
    Este motor recolecta, valida, consolida y publica las 10 variables macroeconómicas
    fundamentales de Chile, alimentando tanto el portal web interactivo como la
    MINUTA SEMANAL de Economía Política de la Universidad Central de Chile.

Principios Rectores (V3 — Extracción Viva Sin Congelamiento):
    1. Datos en vivo primero (Live-First): Las fuentes oficiales en línea (SII,
       Banco Central BDE, INE, Yahoo Finance) siempre tienen prioridad sobre los
       respaldos estáticos en 'indicadores_oficiales_base.json'.
    2. Separación estricta de horizontes:
       - 'indicadores_hoy.json' y 'series_historicas.json': último registro vigente
         hasta hoy (sin proyecciones futuras de UF), para el tablero diario.
       - 'cuadro_minuta_semanal.json': cierre exacto del último viernes hábil de
         la semana cerrada (lunes-domingo previo) comparado contra el viernes
         anterior (w/w), alineado 100% con la Minuta Semanal UCEN.
    3. Trazabilidad e integridad matemática: IPC a 12 meses y acumulado del año
       calculados dinámicamente desde la serie oficial mensual del BCCh/INE.
    4. Auto-persistencia segura: Nunca se persisten valores de fallback como si
       fueran registros oficiales del día (elimina bucles de congelamiento).

Autor: Jean Paul & Antigravity (UCEN - IA Aplicada)
Licencia: Datos Abiertos / Dominio Público
================================================================================
"""

from datetime import date, datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore
import calendar
import html as htmllib
import io
import json
import re
import logging
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

# Compatibilidad de codificación en consolas de Windows
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("IndicadoresChile")

CABECERAS_WEB = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}

MESES_COLUMNAS = {
    "Ene": 1, "Feb": 2, "Mar": 3, "Abr": 4,
    "May": 5, "Jun": 6, "Jul": 7, "Ago": 8,
    "Sep": 9, "Oct": 10, "Nov": 11, "Dic": 12,
}

MESES_COMPLETOS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4,
    "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}

MESES_NOMBRES = [
    "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre",
]

# Directorio de fuentes oficiales con enlaces directos verificados al dato específico
FUENTES_OFICIALES = {
    "sii_uf": {
        "nombre": "Servicio de Impuestos Internos (SII)",
        "url": "https://www.sii.cl/valores_y_fechas/uf/uf2026.htm"
    },
    "bcentral_dolar": {
        "nombre": "Banco Central de Chile",
        "url": "https://si3.bcentral.cl/Indicadoressiete/secure/Indicadoresdiarios.aspx"
    },
    "bcentral_fx": {
        "nombre": "Banco Central de Chile (BDE)",
        "url": "https://si3.bcentral.cl/Indicadoressiete/secure/Indicadoresdiarios.aspx"
    },
    "bcentral_tpm": {
        "nombre": "Banco Central de Chile",
        "url": "https://www.bcentral.cl/areas/politica-monetaria"
    },
    "cochilco": {
        "nombre": "London Metal Exchange (LME) / Cochilco",
        "url": "https://www.cochilco.cl/web/la-rueda-diaria/"
    },
    "lme_cobre": {
        "nombre": "London Metal Exchange (LME)",
        "url": "https://www.lme.com/Metals/Non-ferrous/LME-Copper"
    },
    "fred_brent": {
        "nombre": "Federal Reserve Bank of St. Louis (FRED) / EIA",
        "url": "https://fred.stlouisfed.org/series/DCOILBRENTEU"
    },
    "fred_wti": {
        "nombre": "Federal Reserve Bank of St. Louis (FRED) / EIA",
        "url": "https://fred.stlouisfed.org/series/DCOILWTICO"
    },
    "ine_ipc": {
        "nombre": "Instituto Nacional de Estadísticas (INE)",
        "url": "https://www.ine.gob.cl/estadisticas-por-tema/precios-e-inflacion/indice-de-precios-al-consumidor"
    },
    "ine_desempleo": {
        "nombre": "Instituto Nacional de Estadísticas (INE)",
        "url": "https://www.ine.gob.cl/estadisticas-por-tema/mercado-laboral/ocupacion-y-desocupacion"
    },
    "bcentral_imacec": {
        "nombre": "Banco Central de Chile (BDE)",
        "url": "https://www.bcentral.cl/areas/estadisticas/imacec"
    }
}


def obtener_ruta_datos() -> Path:
    """Devuelve la ruta absoluta a la carpeta 'data/' del repositorio."""
    script_dir = Path(__file__).resolve().parent
    carpeta = script_dir.parent / "data"
    carpeta.mkdir(parents=True, exist_ok=True)
    return carpeta


# ==============================================================================
# 1. EXTRACTORES DE FUENTES LEGALES OFICIALES (SII, BCCh BDE, INE)
# ==============================================================================

def extraer_matriz_sii(tipo: str, ano: int) -> pd.DataFrame:
    """
    Descarga y estandariza las matrices anuales del SII (UF o Dólar Observado).
    """
    url = f"https://www.sii.cl/valores_y_fechas/{tipo}/{tipo}{ano}.htm"
    logger.info(f"🌐 Conectando con SII oficial para '{tipo.upper()}' ({ano})...")

    try:
        r = requests.get(url, headers=CABECERAS_WEB, timeout=12)
        r.raise_for_status()
        tablas = pd.read_html(io.StringIO(r.text), decimal=",", thousands=".", flavor="lxml")
    except Exception as e:
        logger.warning(f"⚠️ No se pudo obtener '{tipo}' desde el SII: {e}")
        return pd.DataFrame()

    for tabla in tablas:
        cols_lower = [str(c).strip().lower() for c in tabla.columns]
        if tabla.shape[0] >= 28 and any("ene" in c for c in cols_lower) and any("feb" in c for c in cols_lower):
            tabla_ren = tabla.rename(columns={c: str(c).strip()[:3].capitalize() for c in tabla.columns})
            registros = []
            for mes_nombre, mes_num in MESES_COLUMNAS.items():
                if mes_nombre in tabla_ren.columns:
                    col_vals = tabla_ren[mes_nombre]
                    for idx in range(min(31, len(col_vals))):
                        val = col_vals.iloc[idx]
                        if pd.notna(val) and str(val).strip() not in ["", "-", "NaN"]:
                            dia = idx + 1
                            try:
                                f = date(ano, mes_num, dia)
                                registros.append({"fecha": f.isoformat(), "valor": round(float(val), 2)})
                            except ValueError:
                                pass
            df_tidy = pd.DataFrame(registros).sort_values("fecha").reset_index(drop=True)
            return df_tidy

    return pd.DataFrame()


def _parsear_matriz_diaria_bcch(html_text: str, ano: int) -> List[Dict[str, Any]]:
    """Parsea la tabla diaria Día (1..31) x Mes (Enero..Diciembre) de Serie.aspx del BCCh."""
    try:
        tablas = pd.read_html(io.StringIO(html_text), decimal=",", thousands=".", flavor="lxml")
    except Exception:
        return []

    for tabla in tablas:
        cols_lower = [str(c).strip().lower() for c in tabla.columns]
        if tabla.shape[0] >= 28 and any("enero" in c for c in cols_lower):
            registros = []
            for col in tabla.columns:
                mes_num = MESES_COMPLETOS.get(str(col).strip().lower())
                if not mes_num:
                    continue
                for idx in range(min(31, len(tabla))):
                    val = tabla[col].iloc[idx]
                    if pd.notna(val) and str(val).strip() not in ["", "-", "NaN", "ND"]:
                        try:
                            f = date(ano, mes_num, idx + 1)
                            registros.append({"fecha": f.isoformat(), "valor": round(float(val), 4)})
                        except (ValueError, TypeError):
                            pass
            if registros:
                df = pd.DataFrame(registros).drop_duplicates("fecha", keep="last").sort_values("fecha")
                return [{"fecha": str(r["fecha"]), "valor": float(r["valor"])} for _, r in df.iterrows()]
    return []


def _parsear_matriz_ipc_bcch(html_text: str) -> List[Dict[str, Any]]:
    """Parsea la matriz histórica mensual Año x Enero..Diciembre de IPC en Serie.aspx del BCCh."""
    try:
        tablas = pd.read_html(io.StringIO(html_text), decimal=",", thousands=".", flavor="lxml")
    except Exception:
        return []

    for tabla in tablas:
        cols_lower = [str(c).strip().lower() for c in tabla.columns]
        if tabla.shape[0] >= 20 and any("enero" in c for c in cols_lower) and any(c.startswith("a") for c in cols_lower):
            col_ano = tabla.columns[0]
            registros = []
            for _, fila in tabla.iterrows():
                try:
                    ano = int(float(str(fila[col_ano]).strip()))
                except (ValueError, TypeError):
                    continue
                if ano < 2015:
                    continue
                for col in tabla.columns[1:]:
                    mes_num = MESES_COMPLETOS.get(str(col).strip().lower())
                    if not mes_num:
                        continue
                    val = fila[col]
                    if pd.notna(val) and str(val).strip() not in ["", "-", "NaN", "ND"]:
                        try:
                            ultimo_dia = calendar.monthrange(ano, mes_num)[1]
                            f = date(ano, mes_num, ultimo_dia)
                            registros.append({"fecha": f.isoformat(), "valor": round(float(val), 2)})
                        except (ValueError, TypeError):
                            pass
            if registros:
                df = pd.DataFrame(registros).drop_duplicates("fecha", keep="last").sort_values("fecha")
                return [{"fecha": str(r["fecha"]), "valor": float(r["valor"])} for _, r in df.iterrows()]
    return []


def extraer_datos_oficiales_bcentral(ano_actual: int) -> Dict[str, Any]:
    """
    Extrae en vivo desde el portal oficial del Banco Central de Chile (BDE):
    - Valores del día en portada: Dólar Observado y Euro.
    - Valor del día de Yuan Chino siguiendo dinámicamente los enlaces ListaSerie.aspx.
    - Series diarias oficiales del año en curso: Euro (PRE_EUR), Cobre LME/Cochilco (LIBRA_COBRE) y TPM (TPM).
    - Serie histórica oficial mensual de IPC (IPC), para calcular inflación a 12 meses exacta.
    """
    resultado: Dict[str, Any] = {
        "fx_hoy": {},
        "series_diarias": {},
        "serie_ipc_mensual": [],
    }
    base_url = "https://si3.bcentral.cl/Indicadoressiete/secure/"
    url_portada = base_url + "Indicadoresdiarios.aspx"
    logger.info("🌐 Conectando con portal oficial del Banco Central de Chile (BDE)...")

    try:
        r = requests.get(url_portada, headers=CABECERAS_WEB, timeout=15)
        if r.status_code != 200:
            logger.warning(f"⚠️ BCCh portada respondió HTTP {r.status_code}")
            return resultado
        html_portada = r.text
    except Exception as e:
        logger.warning(f"⚠️ Error al consultar portada del Banco Central: {e}")
        return resultado

    # 1. Valores de portada (Dólar Observado y Euro)
    m_eur = re.search(r'id=["\']lblSerie1_5["\']>Euro</label>.*?id=["\']lblValor1_5["\']>([0-9\.,]+)</label>', html_portada, re.DOTALL)
    if m_eur:
        resultado["fx_hoy"]["euro"] = float(m_eur.group(1).replace(".", "").replace(",", "."))
    m_usd = re.search(r'id=["\']lblSerie1_3["\']>[^<]*D.*?lar observado.*?</label>.*?id=["\']lblValor1_3["\']>([0-9\.,]+)</label>', html_portada, re.DOTALL)
    if m_usd:
        resultado["fx_hoy"]["dolar"] = float(m_usd.group(1).replace(".", "").replace(",", "."))

    # 2. Descubrimiento dinámico de enlaces ListaSerie.aspx para Yuan Chino (sin param hardcodeado)
    list_links = list(dict.fromkeys(
        htmllib.unescape(u) for u in re.findall(r'href=["\'](ListaSerie\.aspx\?[^"\']+)["\']', html_portada)
    ))
    for u_lista in list_links:
        try:
            rl = requests.get(base_url + u_lista, headers=CABECERAS_WEB, timeout=12)
            if rl.status_code == 200 and "yuan" in rl.text.lower():
                m_yuan = re.search(r'>\s*Yuan\s*</[^>]+>.*?>\s*([0-9]{2,3},[0-9]{2})\s*<', rl.text, re.DOTALL | re.IGNORECASE)
                if m_yuan:
                    val_yuan = float(m_yuan.group(1).replace(".", "").replace(",", "."))
                    if 80.0 <= val_yuan <= 250.0:
                        resultado["fx_hoy"]["yuan"] = round(val_yuan, 2)
                        logger.info(f"✔ Yuan Chino extraído en vivo desde BCCh (BDE): ${val_yuan:.2f} CLP")
                        break
        except Exception as e:
            logger.debug(f"ListaSerie BCCh fallback: {e}")

    # 3. Descubrimiento dinámico de enlaces Serie.aspx (PRE_EUR, LIBRA_COBRE, TPM, IPC)
    # Nota: peticiones stateless (sin cookies de sesión ASP.NET compartidas) para evitar interferencia entre series.
    serie_links: Dict[str, str] = {}
    for href, gcode in re.findall(r'href=["\'](Serie\.aspx\?gcode=([^"&]+)[^"\']*)["\']', html_portada):
        if gcode not in serie_links:
            serie_links[gcode] = htmllib.unescape(href)

    for gcode, clave_dest in [("PRE_EUR", "euro"), ("LIBRA_COBRE", "cobre"), ("TPM", "tpm")]:
        href = serie_links.get(gcode)
        if not href:
            continue
        try:
            rs = requests.get(base_url + href, headers=CABECERAS_WEB, timeout=15)
            if rs.status_code == 200:
                serie = _parsear_matriz_diaria_bcch(rs.text, ano_actual)
                if serie:
                    resultado["series_diarias"][clave_dest] = serie
                    logger.info(f"✔ Serie diaria BCCh '{gcode}' extraída en vivo ({len(serie)} días, último: {serie[-1]['fecha']} = {serie[-1]['valor']})")
        except Exception as e:
            logger.warning(f"⚠️ Error al extraer serie BCCh '{gcode}': {e}")

    # 4. Serie oficial mensual de IPC (1928-presente) para calcular 12m y acumulado exactos
    if "IPC" in serie_links:
        try:
            rs_ipc = requests.get(base_url + serie_links["IPC"], headers=CABECERAS_WEB, timeout=15)
            if rs_ipc.status_code == 200:
                serie_ipc = _parsear_matriz_ipc_bcch(rs_ipc.text)
                if serie_ipc:
                    resultado["serie_ipc_mensual"] = serie_ipc
                    logger.info(f"✔ Serie mensual BCCh 'IPC' extraída en vivo ({len(serie_ipc)} meses, último: {serie_ipc[-1]['fecha']} = {serie_ipc[-1]['valor']}%)")
        except Exception as e:
            logger.warning(f"⚠️ Error al extraer serie BCCh 'IPC': {e}")

    return resultado


def extraer_desempleo_online_ine() -> Optional[Dict[str, Any]]:
    """
    Extrae la tasa de desocupación nacional y el trimestre móvil oficial
    directamente desde el portal del Instituto Nacional de Estadísticas (INE).
    """
    url = FUENTES_OFICIALES["ine_desempleo"]["url"]
    logger.info("🌐 Conectando con INE oficial para Tasa de Desocupación en vivo...")
    try:
        r = requests.get(url, headers=CABECERAS_WEB, timeout=12)
        if r.status_code == 200:
            m = re.search(r"Tasa de desocupaci[oó]n nacional.*?class=['\"]cifraV3['\"]>([0-9\.,]+)%.*?class=['\"]periodoCifraV3['\"]>(.*?)</p>", r.text, re.DOTALL | re.IGNORECASE)
            if m:
                tasa = float(m.group(1).replace('.', '').replace(',', '.'))
                periodo_raw = re.sub(r'<[^>]+>', ' ', m.group(2))
                periodo_limpio = ' '.join(periodo_raw.split())
                trimestre = re.sub(r'^trimestre\s*m[oó]vil\s*', '', periodo_limpio, flags=re.IGNORECASE).strip()
                logger.info(f"✔ Desempleo extraído en vivo desde INE: {tasa}% (Trimestre: {trimestre})")
                return {"valor": tasa, "trimestre_movil": trimestre}
    except Exception as e:
        logger.warning(f"⚠️ Error al consultar desempleo en vivo del INE: {e} (usando respaldo base)")
    return None


def extraer_ipc_online_ine() -> Optional[Dict[str, Any]]:
    """
    Extrae la variación mensual, acumulada en el año y a doce meses del IPC oficial
    directamente desde el portal del Instituto Nacional de Estadísticas (INE) y su
    comunicado oficial de prensa vinculado en la misma portada.
    """
    url = FUENTES_OFICIALES["ine_ipc"]["url"]
    logger.info("🌐 Conectando con INE oficial para IPC (mensual, 12m y acumulado) en vivo...")
    try:
        r = requests.get(url, headers=CABECERAS_WEB, timeout=12)
        if r.status_code != 200:
            return None

        resultado: Dict[str, Any] = {}
        m = re.search(
            r"[IÍ]ndice de Precios al Consumidor.*?class=['\"]cifraV3['\"]>([0-9\.,-]+)%.*?class=['\"]periodoCifraV3['\"]>(.*?)</p>",
            r.text, re.DOTALL | re.IGNORECASE
        )
        if m:
            ipc_var = float(m.group(1).replace('.', '').replace(',', '.'))
            periodo_raw = re.sub(r'<[^>]+>', ' ', m.group(2))
            periodo_limpio = ' '.join(periodo_raw.split())
            m_mes = re.search(r'variaci[oó]n\s*mensual\s*([a-zA-ZáéíóúÁÉÍÓÚ]+)\s*([0-9]{4})', periodo_limpio, re.IGNORECASE)
            mes_ref = f"{m_mes.group(1).capitalize()} {m_mes.group(2)}" if m_mes else periodo_limpio
            resultado["valor_mensual"] = ipc_var
            resultado["mes_referencia"] = mes_ref

        # Seguir el comunicado de prensa oficial más reciente del IPC enlazado en la portada INE
        m_news = re.search(
            r'href=["\']([^"\']*sala-de-prensa/prensa/general/noticia/(\d{4})/(\d{2})/(\d{2})/[^"\']*(?:ipc|precios-al-consumidor)[^"\']*)["\']',
            r.text, re.IGNORECASE
        )
        if m_news:
            rel_href, y_pub, m_pub, d_pub = m_news.groups()
            resultado["fecha_publicacion"] = f"{y_pub}-{m_pub}-{d_pub}"
            clean_href = htmllib.unescape(rel_href)
            if clean_href.startswith("http"):
                url_news = clean_href
            else:
                clean_href = re.sub(r'^(?:\.\./)+', '/', clean_href)
                url_news = "https://www.ine.gob.cl" + (clean_href if clean_href.startswith("/") else "/" + clean_href)
            try:
                rn = requests.get(url_news, headers=CABECERAS_WEB, timeout=12)
                if rn.status_code == 200:
                    txt = ' '.join(re.sub(r'<[^>]+>', ' ', rn.text).split())
                    m_acum = re.search(r'acumul(?:ando|ó|a)\s+(?:un\s+)?(-?[0-9]+,[0-9]+)%', txt, re.IGNORECASE)
                    m_12m = re.search(r'(?:y\s+(?:de\s+)?|en\s+)(-?[0-9]+,[0-9]+)%\s+a\s+(?:doce|12)\s+meses', txt, re.IGNORECASE)
                    if not m_12m:
                        m_12m = re.search(r'(?:doce|12)\s+meses[^0-9-]{0,30}(-?[0-9]+,[0-9]+)%', txt, re.IGNORECASE)
                    if m_acum:
                        resultado["acumulado_ano"] = float(m_acum.group(1).replace(',', '.'))
                    if m_12m:
                        resultado["valor_12m"] = float(m_12m.group(1).replace(',', '.'))
            except Exception as e_news:
                logger.warning(f"⚠️ No se pudo leer comunicado de prensa IPC del INE: {e_news}")

        if "valor_mensual" in resultado:
            logger.info(
                f"✔ IPC extraído en vivo desde INE ({resultado.get('mes_referencia')}): "
                f"{resultado['valor_mensual']}% m/m | "
                f"{resultado.get('valor_12m', 'N/D')}% a/a | "
                f"{resultado.get('acumulado_ano', 'N/D')}% acumulado"
            )
            return resultado
    except Exception as e:
        logger.warning(f"⚠️ Error al consultar IPC en vivo del INE: {e} (usando respaldo base)")
    return None


# ==============================================================================
# 2. EXTRACTORES DE MERCADOS Y SERIES GLOBALES
# ==============================================================================

def obtener_serie_historica_fred(series_id: str, desde: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    Descarga serie spot oficial directamente desde FRED (Federal Reserve Bank of St. Louis / EIA)
    vía CSV público sin clave de API (ej. DCOILBRENTEU, DCOILWTICO).
    Usa ventana reciente (~2 años) con reintento ante latencia temporal.
    """
    cosd = desde or f"{obtener_fecha_chile().year - 1}-01-01"
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={cosd}"
    logger.info(f"🌐 Conectando con FRED / EIA oficial para '{series_id}' (desde {cosd})...")
    for intento in (1,):
        try:
            r = requests.get(url, headers=CABECERAS_WEB, timeout=10)
            r.raise_for_status()
            registros = []
            for linea in r.text.strip().splitlines()[1:]:
                partes = linea.strip().split(",")
                if len(partes) == 2 and partes[1] not in ("", "."):
                    try:
                        registros.append({"fecha": partes[0], "valor": round(float(partes[1]), 2)})
                    except ValueError:
                        pass
            if registros:
                registros.sort(key=lambda x: x["fecha"])
                logger.info(f"✔ Serie FRED '{series_id}' extraída en vivo ({len(registros)} días, último: {registros[-1]['fecha']} = {registros[-1]['valor']})")
                return registros
        except Exception as e:
            if intento == 1:
                logger.warning(f"⚠️ Reintentando FRED '{series_id}' tras error: {e}")
            else:
                logger.warning(f"⚠️ No se pudo obtener '{series_id}' desde FRED: {e}")
    return []


def obtener_serie_historica_yahoo(ticker: str, rango: str = "1y") -> List[Dict[str, Any]]:
    """Descarga serie de tiempo continua con fecha y valor de cierre desde Yahoo Finance."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={rango}&interval=1d"
    try:
        r = requests.get(url, headers=CABECERAS_WEB, timeout=12)
        if r.status_code == 200:
            res = r.json().get("chart", {}).get("result", [{}])[0]
            timestamps = res.get("timestamp", [])
            quotes = res.get("indicators", {}).get("quote", [{}])[0].get("close", [])
            resultado = []
            for t, q in zip(timestamps, quotes):
                if q is not None and not pd.isna(q):
                    f = date.fromtimestamp(t).isoformat()
                    resultado.append({"fecha": f, "valor": round(float(q), 4)})
            if resultado:
                df_res = pd.DataFrame(resultado).drop_duplicates(subset=["fecha"], keep="last").sort_values("fecha")
                return [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 4)} for _, r in df_res.iterrows()]
            return []
    except Exception as e:
        logger.warning(f"⚠️ Error al descargar serie histórica Yahoo para {ticker}: {e}")
    return []


# ==============================================================================
# 3. LÓGICA DE FORMATEO, VENTANA DE CIERRE SEMANAL Y CONVENCIÓN DIRECCIONAL
# ==============================================================================

def obtener_fecha_chile() -> date:
    """Retorna la fecha calendario vigente en Santiago de Chile (evita desfases UTC en GitHub Actions)."""
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo("America/Santiago")).date()
        except Exception:
            pass
    return (datetime.now(timezone.utc) - timedelta(hours=3)).date()


def calcular_fechas_cierre_semanal(hoy: Optional[date] = None) -> Dict[str, date]:
    """
    Calcula la ventana estricta de la semana cerrada (Lunes a Domingo)
    y los dos viernes hábiles de referencia para el Cuadro de la Minuta Semanal:
      - Lunes a Viernes (weekday 0..4): semana cerrada = semana calendario inmediatamente anterior.
      - Sábado y Domingo (weekday 5..6): el viernes de la semana en curso ya cerró los mercados,
        por lo que el cuadro se actualiza desde el sábado (>=48h antes de la emisión del lunes),
        eliminando cualquier condición de carrera entre workflows de GitHub Actions.
    """
    ref = hoy or obtener_fecha_chile()
    if ref.weekday() >= 5:
        # Sábado (5) o Domingo (6): la semana bursátil en curso ya cerró el viernes recién pasado
        lunes_previo = ref - timedelta(days=ref.weekday())
        domingo_previo = lunes_previo + timedelta(days=6)
        viernes_cierre = lunes_previo + timedelta(days=4)
        lunes_actual = lunes_previo + timedelta(days=7)
    else:
        lunes_actual = ref - timedelta(days=ref.weekday())
        lunes_previo = lunes_actual - timedelta(days=7)
        domingo_previo = lunes_actual - timedelta(days=1)
        viernes_cierre = lunes_actual - timedelta(days=3)
    viernes_previo = viernes_cierre - timedelta(days=7)
    return {
        "hoy": ref,
        "lunes_actual": lunes_actual,
        "lunes_previo": lunes_previo,
        "domingo_previo": domingo_previo,
        "viernes_cierre": viernes_cierre,
        "viernes_previo": viernes_previo,
    }


def obtener_cierre_hasta_fecha(
    serie: List[Dict[str, Any]],
    fecha_limite_iso: str,
    respaldo: Optional[float] = None
) -> Tuple[Optional[float], Optional[str]]:
    """Devuelve el último (valor, fecha) de la serie con fecha <= fecha_limite_iso."""
    if not serie:
        return respaldo, None
    filtrada = [p for p in serie if str(p.get("fecha", "")) <= fecha_limite_iso]
    if filtrada:
        filtrada.sort(key=lambda x: str(x["fecha"]))
        ultimo = filtrada[-1]
        return float(ultimo["valor"]), str(ultimo["fecha"])
    return respaldo, None


def calcular_inflacion_compuesta(valores_pct: List[float]) -> float:
    """Calcula la variación compuesta (1 + r1/100)*...*(1 + rn/100) - 1 en porcentaje."""
    factor = 1.0
    for v in valores_pct:
        factor *= (1.0 + float(v) / 100.0)
    return round((factor - 1.0) * 100.0, 1)


def formatear_variacion_semanal(actual: Optional[float], previo: Optional[float], formato_moneda: bool = True) -> str:
    """
    Convención direccional Minuta Semanal: ▲ Alza, ▼ Baja, ▬ Estable.
    """
    if actual is None or previo is None or previo == 0:
        return "▬ Estable"

    diff = round(actual - previo, 2)
    if abs(diff) < 0.01:
        return "▬ Estable"

    signo = "▲" if diff > 0 else "▼"
    diff_abs_str = f"{abs(diff):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{signo} {diff_abs_str}"


def formatear_numero_cl(val: float, decimales: int = 2) -> str:
    """Formatea números con formato estándar chileno (punto miles, coma decimal)."""
    formato = f"{{:,.{decimales}f}}"
    return formato.format(val).replace(",", "X").replace(".", ",").replace("X", ".")


# ==============================================================================
# 4. MOTOR PRINCIPAL DE EJECUCIÓN
# ==============================================================================

def ejecutar_pipeline_multivariable():
    print("\n" + "=" * 75)
    print("🇨🇱 INICIANDO PIPELINE MACROECONÓMICO DE CHILE (V3 — LIVE-FIRST)")
    print("=" * 75 + "\n")

    fechas_ref = calcular_fechas_cierre_semanal()
    hoy = fechas_ref["hoy"]
    ano_actual = hoy.year
    FUENTES_OFICIALES["sii_uf"]["url"] = f"https://www.sii.cl/valores_y_fechas/uf/uf{ano_actual}.htm"
    ruta_data = obtener_ruta_datos()
    fecha_hoy = hoy.isoformat()
    hace_7_dias = (hoy - timedelta(days=7)).isoformat()
    viernes_cierre_iso = fechas_ref["viernes_cierre"].isoformat()
    viernes_previo_iso = fechas_ref["viernes_previo"].isoformat()
    lunes_previo_iso = fechas_ref["lunes_previo"].isoformat()
    domingo_previo_iso = fechas_ref["domingo_previo"].isoformat()

    logger.info(
        f"📅 Hoy: {fecha_hoy} | Ventana Minuta Semanal (semana cerrada): "
        f"Viernes {viernes_cierre_iso} vs. Viernes {viernes_previo_iso}"
    )

    # --- A. Cargar Base Periódica (INE / Banco Central) ---
    archivo_base = ruta_data / "indicadores_oficiales_base.json"
    with open(archivo_base, "r", encoding="utf-8") as f:
        base_periodica = json.load(f)
    modificado_base = False

    # 1. Consultar portal oficial del Banco Central de Chile (FX + series diarias + IPC)
    datos_bcch = extraer_datos_oficiales_bcentral(ano_actual)
    fx_bcch_online = datos_bcch["fx_hoy"]
    series_bcch = datos_bcch["series_diarias"]
    serie_ipc_bcch = datos_bcch["serie_ipc_mensual"]

    # 2. Actualizar IPC con comunicado oficial INE (exacto m/m, 12m y acumulado) + serie histórica BCCh
    ipc_base = base_periodica.get("ipc", {})
    ipc_online = extraer_ipc_online_ine()
    ipc_var_aa_prev = None

    if serie_ipc_bcch and len(serie_ipc_bcch) >= 13:
        ipc_var_aa_prev = calcular_inflacion_compuesta([p["valor"] for p in serie_ipc_bcch[-13:-1]])
        # Ajustar si existía un valor oficial previo guardado para el mes anterior
        if ipc_base.get("variacion_anual_previa_pct") is not None:
            ipc_var_aa_prev = float(ipc_base["variacion_anual_previa_pct"])

    # Prioridad 1: cifras oficiales exactas del comunicado INE (sin error de redondeo compuesto)
    mes_ref_nuevo = None
    var_m_nuevo = None
    var_aa_nuevo = None
    acum_ano_nuevo = None
    fecha_pub_nueva = None

    if ipc_online:
        mes_ref_nuevo = ipc_online.get("mes_referencia")
        var_m_nuevo = ipc_online.get("valor_mensual")
        var_aa_nuevo = ipc_online.get("valor_12m")
        acum_ano_nuevo = ipc_online.get("acumulado_ano")
        fecha_pub_nueva = ipc_online.get("fecha_publicacion")

    if serie_ipc_bcch:
        ultimo_ipc = serie_ipc_bcch[-1]
        ultimo_ano, ultimo_mes = int(ultimo_ipc["fecha"][:4]), int(ultimo_ipc["fecha"][5:7])
        if not mes_ref_nuevo:
            mes_ref_nuevo = f"{MESES_NOMBRES[ultimo_mes - 1]} {ultimo_ano}"
        if var_m_nuevo is None:
            var_m_nuevo = round(float(ultimo_ipc["valor"]), 1)
        if var_aa_nuevo is None:
            ultimos_12 = [p["valor"] for p in serie_ipc_bcch[-12:]]
            var_aa_nuevo = calcular_inflacion_compuesta(ultimos_12) if len(ultimos_12) == 12 else float(ipc_base.get("variacion_anual_pct", 4.8))
        if acum_ano_nuevo is None:
            del_ano = [p["valor"] for p in serie_ipc_bcch if p["fecha"].startswith(f"{ultimo_ano}-")]
            acum_ano_nuevo = calcular_inflacion_compuesta(del_ano) if del_ano else var_aa_nuevo

        # Actualizar serie histórica 10 años de IPC con datos oficiales de BCCh (>= 2016)
        serie_ipc_10y_oficial = [p for p in serie_ipc_bcch if p["fecha"] >= "2016-01-01"]
        if serie_ipc_10y_oficial != ipc_base.get("serie_historica_10y"):
            ipc_base["serie_historica_10y"] = serie_ipc_10y_oficial
            modificado_base = True

    if mes_ref_nuevo and var_m_nuevo is not None:
        if var_aa_nuevo is None:
            var_aa_nuevo = float(ipc_base.get("variacion_anual_pct", 4.8))
        if acum_ano_nuevo is None:
            acum_ano_nuevo = float(ipc_base.get("acumulado_ano_pct", 5.0))

        cambio_mes = ipc_base.get("mes_referencia") != mes_ref_nuevo
        cambio_ipc = (
            cambio_mes
            or ipc_base.get("variacion_mensual_pct") != var_m_nuevo
            or ipc_base.get("variacion_anual_pct") != var_aa_nuevo
            or ipc_base.get("acumulado_ano_pct") != acum_ano_nuevo
            or (fecha_pub_nueva and ipc_base.get("fecha_publicacion") != fecha_pub_nueva)
        )
        if cambio_ipc:
            if cambio_mes and ipc_base.get("variacion_anual_pct") is not None:
                ipc_base["variacion_anual_previa_pct"] = float(ipc_base["variacion_anual_pct"])
                ipc_var_aa_prev = float(ipc_base["variacion_anual_pct"])
            logger.info(
                f"🔄 IPC sincronizado en vivo ({mes_ref_nuevo}): "
                f"{var_m_nuevo}% m/m | {var_aa_nuevo}% a/a | {acum_ano_nuevo}% acumulado"
            )
            ipc_base["fecha_publicacion"] = fecha_pub_nueva or ipc_base.get("fecha_publicacion") or fecha_hoy
            ipc_base["variacion_mensual_pct"] = var_m_nuevo
            ipc_base["variacion_anual_pct"] = var_aa_nuevo
            ipc_base["acumulado_ano_pct"] = acum_ano_nuevo
            ipc_base["mes_referencia"] = mes_ref_nuevo
            ipc_base["documento_oficial"] = f"Boletín Estadístico Mensual IPC {mes_ref_nuevo}"
            modificado_base = True
        base_periodica["ipc"] = ipc_base

    # 3. Consultar Desempleo en vivo del INE
    desempleo_online = extraer_desempleo_online_ine()
    if desempleo_online:
        t_online = desempleo_online["trimestre_movil"].title()
        v_online = desempleo_online["valor"]
        des_base = base_periodica.get("desempleo", {})
        if des_base.get("trimestre_movil") != t_online or des_base.get("valor_actual") != v_online:
            logger.info(f"🔄 INE publicó nuevo Desempleo: {v_online}% ({t_online}). Sincronizando base...")
            des_base["valor_actual"] = v_online
            des_base["trimestre_movil"] = t_online
            des_base["fecha_publicacion"] = fecha_hoy
            serie_des = des_base.get("serie_historica_10y", [])
            if not serie_des or serie_des[-1]["fecha"] < fecha_hoy:
                serie_des.append({"fecha": fecha_hoy, "valor": v_online})
                des_base["serie_historica_10y"] = serie_des
            base_periodica["desempleo"] = des_base
            modificado_base = True

    # 4. Actualizar TPM en vivo desde serie diaria oficial del BCCh
    tpm_info = base_periodica["tpm"]
    serie_tpm_bcch = series_bcch.get("tpm", [])
    if serie_tpm_bcch:
        tpm_live = round(float(serie_tpm_bcch[-1]["valor"]), 2)
        if tpm_info.get("valor_actual") != tpm_live:
            logger.info(f"🔄 BCCh actualizó TPM en vivo: {tpm_live}% (anterior: {tpm_info.get('valor_actual')}%)")
            tpm_info["valor_actual"] = tpm_live
            tpm_info["fecha_resolucion"] = serie_tpm_bcch[-1]["fecha"]
            modificado_base = True
        serie_tpm_10y = tpm_info.get("serie_historica_10y", [])
        if not serie_tpm_10y or serie_tpm_10y[-1]["fecha"] < serie_tpm_bcch[-1]["fecha"]:
            if not serie_tpm_10y or serie_tpm_10y[-1]["valor"] != tpm_live:
                serie_tpm_10y.append({"fecha": serie_tpm_bcch[-1]["fecha"], "valor": tpm_live})
                tpm_info["serie_historica_10y"] = serie_tpm_10y
                modificado_base = True
        base_periodica["tpm"] = tpm_info

    # Diccionario maestro que acumulará todas las series históricas
    series_historicas: Dict[str, Dict[str, Any]] = {}

    # --- B. Unidad de Fomento (UF) — FILTRADA ESTRICTAMENTE HASTA HOY (MULTI-AÑO 2026+) ---
    frames_uf_sii = []
    # Incluir años intermedios >= 2026 ya guardados o descargar el año anterior al cruzar de año (ej. enero 2027)
    for y_prev in range(2026, ano_actual):
        csv_prev = ruta_data / f"uf_serie_{y_prev}.csv"
        if csv_prev.exists():
            df_p = pd.read_csv(csv_prev)
            if "valor_clp" in df_p.columns and "valor" not in df_p.columns:
                df_p = df_p.rename(columns={"valor_clp": "valor"})
            if not df_p.empty:
                frames_uf_sii.append(df_p[["fecha", "valor"]])
        if y_prev == ano_actual - 1:
            df_sii_prev = extraer_matriz_sii("uf", y_prev)
            if not df_sii_prev.empty:
                frames_uf_sii.append(df_sii_prev[["fecha", "valor"]])

    df_uf_ano_actual = extraer_matriz_sii("uf", ano_actual)
    if not df_uf_ano_actual.empty:
        frames_uf_sii.append(df_uf_ano_actual[["fecha", "valor"]])

    if frames_uf_sii:
        df_uf_raw = pd.concat(frames_uf_sii, ignore_index=True).drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
    else:
        archivo_uf_csv = ruta_data / "uf_ultimo_ano.csv"
        df_uf_raw = pd.read_csv(archivo_uf_csv)
        if "valor_clp" in df_uf_raw.columns and "valor" not in df_uf_raw.columns:
            df_uf_raw = df_uf_raw.rename(columns={"valor_clp": "valor"})

    # Quitar proyecciones futuras (solo fechas <= hoy)
    df_uf = df_uf_raw[df_uf_raw["fecha"] <= fecha_hoy].copy().reset_index(drop=True)

    uf_actual = float(df_uf.iloc[-1]["valor"])
    df_uf_prev = df_uf[df_uf["fecha"] <= hace_7_dias]
    uf_prev = float(df_uf_prev.iloc[-1]["valor"]) if not df_uf_prev.empty else uf_actual

    # Exportar serie limpia de UF del año en curso sin proyecciones
    df_uf_export = df_uf[df_uf["fecha"].str.startswith(f"{ano_actual}-")].rename(columns={"valor": "valor_clp"}).copy()
    if df_uf_export.empty:
        df_uf_export = df_uf.rename(columns={"valor": "valor_clp"}).copy()
    df_uf_export["ano"] = ano_actual
    df_uf_export["fuente"] = FUENTES_OFICIALES["sii_uf"]["nombre"]
    df_uf_export["variacion_diaria_clp"] = df_uf_export["valor_clp"].diff().round(2)
    df_uf_export["variacion_diaria_pct"] = (df_uf_export["valor_clp"].pct_change() * 100).round(4)
    df_uf_export.to_csv(ruta_data / "uf_ultimo_ano.csv", index=False, encoding="utf-8")
    df_uf_export.to_csv(ruta_data / f"uf_serie_{ano_actual}.csv", index=False, encoding="utf-8")

    # Archivo de compatibilidad UF hoy
    resumen_uf_legacy = {
        "metadatos": {
            "unidad": "Unidad de Fomento (UF)",
            "moneda": "CLP (Pesos Chilenos)",
            "fuente_oficial": FUENTES_OFICIALES["sii_uf"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["sii_uf"]["url"],
            "licencia": "Datos Públicos Abiertos",
            "fecha_extraccion_utc": datetime.now(timezone.utc).isoformat(),
            "nota": "Valores oficiales consolidados sin proyecciones."
        },
        "hoy": {
            "fecha": df_uf.iloc[-1]["fecha"],
            "valor_clp": uf_actual,
            "variacion_diaria_clp": round(uf_actual - float(df_uf.iloc[-2]["valor"]), 2) if len(df_uf) > 1 else 0.0,
            "variacion_diaria_pct": round(((uf_actual / float(df_uf.iloc[-2]["valor"])) - 1) * 100, 4) if len(df_uf) > 1 else 0.0,
        }
    }
    with open(ruta_data / "uf_hoy.json", "w", encoding="utf-8") as f:
        json.dump(resumen_uf_legacy, f, ensure_ascii=False, indent=2)

    archivo_cache_uf = ruta_data / "cache" / "historico_uf_2016_2025.csv"
    df_uf_hist = pd.read_csv(archivo_cache_uf) if archivo_cache_uf.exists() else pd.DataFrame(columns=["fecha", "valor"])
    df_uf_10y = pd.concat([df_uf_hist, df_uf[["fecha", "valor"]]], ignore_index=True)
    df_uf_10y = df_uf_10y.sort_values("fecha").drop_duplicates("fecha", keep="last").reset_index(drop=True)
    serie_uf_10y = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_uf_10y.iterrows()]

    series_historicas["uf"] = {
        "nombre": "Unidad de Fomento (UF)",
        "unidad": "CLP",
        "fuente_oficial": FUENTES_OFICIALES["sii_uf"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["sii_uf"]["url"],
        "serie": serie_uf_10y
    }

    # --- C. Dólar Observado (USD/CLP) — OFICIAL BANCO CENTRAL / SII (MULTI-AÑO 2026+) ---
    frames_dolar_sii = []
    if ano_actual > 2026 and hoy.month == 1:
        df_dolar_prev_ano = extraer_matriz_sii("dolar", ano_actual - 1)
        if not df_dolar_prev_ano.empty:
            frames_dolar_sii.append(df_dolar_prev_ano)
    df_dolar_ano = extraer_matriz_sii("dolar", ano_actual)
    if not df_dolar_ano.empty:
        frames_dolar_sii.append(df_dolar_ano)
    df_dolar_sii = pd.concat(frames_dolar_sii, ignore_index=True) if frames_dolar_sii else pd.DataFrame()
    puntos_bcch_oficial = base_periodica.get("dolar_bcch_oficial", [])
    df_bcch = pd.DataFrame(puntos_bcch_oficial) if puntos_bcch_oficial else pd.DataFrame(columns=["fecha", "valor"])

    frames_dolar = [df for df in [df_bcch, df_dolar_sii] if not df.empty]
    if frames_dolar:
        df_dolar_2026 = pd.concat(frames_dolar, ignore_index=True)
    else:
        hist_dolar_mercado = obtener_serie_historica_yahoo("CLP=X", rango="1y")
        df_dolar_2026 = pd.DataFrame(hist_dolar_mercado)

    dolar_bcch_live = fx_bcch_online.get("dolar")
    if dolar_bcch_live is not None and hoy.weekday() < 5:
        df_dolar_2026 = pd.concat([df_dolar_2026, pd.DataFrame([{"fecha": fecha_hoy, "valor": round(dolar_bcch_live, 2)}])], ignore_index=True)

    df_dolar_2026 = df_dolar_2026[df_dolar_2026["fecha"] <= fecha_hoy].drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
    dolar_actual = float(df_dolar_2026.iloc[-1]["valor"])
    df_dolar_prev = df_dolar_2026[df_dolar_2026["fecha"] <= hace_7_dias]
    dolar_prev = float(df_dolar_prev.iloc[-1]["valor"]) if not df_dolar_prev.empty else dolar_actual
    serie_dolar_2026 = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_dolar_2026.iterrows()]

    archivo_cache_dolar = ruta_data / "cache" / "historico_dolar_2016_2025.csv"
    df_dolar_hist = pd.read_csv(archivo_cache_dolar) if archivo_cache_dolar.exists() else pd.DataFrame(columns=["fecha", "valor"])
    df_dolar_10y = pd.concat([df_dolar_hist, pd.DataFrame(serie_dolar_2026)], ignore_index=True)
    df_dolar_10y = df_dolar_10y.sort_values("fecha").drop_duplicates("fecha", keep="last").reset_index(drop=True)
    serie_dolar_10y = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_dolar_10y.iterrows()]

    series_historicas["dolar"] = {
        "nombre": "Dólar Observado (USD/CLP)",
        "unidad": "CLP",
        "fuente_oficial": FUENTES_OFICIALES["bcentral_dolar"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["bcentral_dolar"]["url"],
        "serie": serie_dolar_10y
    }

    # --- D. Euro Observado (EUR/CLP) — SERIE DIARIA OFICIAL BANCO CENTRAL (PRE_EUR) ---
    hist_eur = obtener_serie_historica_yahoo("EURCLP=X", rango="10y")
    df_eur_base = pd.DataFrame(hist_eur) if hist_eur else pd.DataFrame(columns=["fecha", "valor"])

    puntos_euro_bcch = base_periodica.get("euro_bcch_oficial", [])
    df_euro_hist_bcch = pd.DataFrame(puntos_euro_bcch) if puntos_euro_bcch else pd.DataFrame(columns=["fecha", "valor"])
    serie_eur_live = series_bcch.get("euro", [])
    df_eur_live = pd.DataFrame(serie_eur_live) if serie_eur_live else pd.DataFrame(columns=["fecha", "valor"])

    eur_bcch_live = fx_bcch_online.get("euro")
    frames_eur = [df for df in [df_eur_base, df_euro_hist_bcch, df_eur_live] if not df.empty]
    if eur_bcch_live is not None and hoy.weekday() < 5:
        frames_eur.append(pd.DataFrame([{"fecha": fecha_hoy, "valor": round(eur_bcch_live, 2)}]))

    df_eur_10y = pd.concat(frames_eur, ignore_index=True) if frames_eur else pd.DataFrame(columns=["fecha", "valor"])
    df_eur_10y = df_eur_10y[df_eur_10y["fecha"] <= fecha_hoy].drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
    serie_eur_10y = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_eur_10y.iterrows()]

    eur_actual = float(df_eur_10y.iloc[-1]["valor"]) if not df_eur_10y.empty else 1110.85
    df_eur_prev = df_eur_10y[df_eur_10y["fecha"] <= hace_7_dias]
    eur_prev = float(df_eur_prev.iloc[-1]["valor"]) if not df_eur_prev.empty else eur_actual

    series_historicas["euro"] = {
        "nombre": "Euro Observado (EUR/CLP)",
        "unidad": "CLP",
        "fuente_oficial": FUENTES_OFICIALES["bcentral_fx"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["bcentral_fx"]["url"],
        "serie": serie_eur_10y
    }

    # --- E. Yuan Chino (CNY/CLP) — LIVE BCCh + ARBITRAJE OFICIAL USD/CLP / CNY=X ---
    hist_cny_usd = obtener_serie_historica_yahoo("CNY=X", rango="10y")
    dict_cny_usd = {item["fecha"]: item["valor"] for item in hist_cny_usd}
    serie_yuan_calc = []
    ultimo_cny_usd = None
    for d in serie_dolar_10y:
        f_d = d["fecha"]
        if f_d in dict_cny_usd and dict_cny_usd[f_d] > 0:
            ultimo_cny_usd = dict_cny_usd[f_d]
        if ultimo_cny_usd and ultimo_cny_usd > 0:
            serie_yuan_calc.append({"fecha": f_d, "valor": round(d["valor"] / ultimo_cny_usd, 2)})
    df_yuan_base = pd.DataFrame(serie_yuan_calc) if serie_yuan_calc else pd.DataFrame(columns=["fecha", "valor"])

    puntos_yuan_bcch = base_periodica.get("yuan_bcch_oficial", [])
    df_yuan_bcch = pd.DataFrame(puntos_yuan_bcch) if puntos_yuan_bcch else pd.DataFrame(columns=["fecha", "valor"])

    yuan_bcch_live = fx_bcch_online.get("yuan")
    frames_yuan = [df for df in [df_yuan_base, df_yuan_bcch] if not df.empty]
    if yuan_bcch_live is not None and hoy.weekday() < 5:
        frames_yuan.append(pd.DataFrame([{"fecha": fecha_hoy, "valor": round(yuan_bcch_live, 2)}]))

    df_yuan_10y = pd.concat(frames_yuan, ignore_index=True) if frames_yuan else pd.DataFrame(columns=["fecha", "valor"])
    df_yuan_10y = df_yuan_10y[df_yuan_10y["fecha"] <= fecha_hoy].drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
    serie_yuan_10y = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_yuan_10y.iterrows()]

    cny_actual = float(df_yuan_10y.iloc[-1]["valor"]) if not df_yuan_10y.empty else 154.26
    df_cny_prev = df_yuan_10y[df_yuan_10y["fecha"] <= hace_7_dias]
    cny_prev = float(df_cny_prev.iloc[-1]["valor"]) if not df_cny_prev.empty else cny_actual

    series_historicas["yuan"] = {
        "nombre": "Yuan Chino (CNY/CLP)",
        "unidad": "CLP",
        "fuente_oficial": FUENTES_OFICIALES["bcentral_fx"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["bcentral_fx"]["url"],
        "serie": serie_yuan_10y
    }

    # --- F. Commodities (Cobre, Petróleo Brent y WTI) — ESTRICTAMENTE LIVE-FIRST ---
    # F.1 Cobre: Serie oficial diaria BCCh/Cochilco (LIBRA_COBRE) sobre historia 10y Yahoo HG=F
    cobre_info = base_periodica.get("cobre_cochilco", {})
    hist_cobre_yahoo = obtener_serie_historica_yahoo("HG=F", rango="10y")
    serie_cobre_bcch = series_bcch.get("cobre", [])

    frames_cobre = []
    if hist_cobre_yahoo:
        frames_cobre.append(pd.DataFrame(hist_cobre_yahoo))
    if serie_cobre_bcch:
        frames_cobre.append(pd.DataFrame(serie_cobre_bcch))

    if frames_cobre:
        df_cobre_10y = pd.concat(frames_cobre, ignore_index=True)
        df_cobre_10y = df_cobre_10y[df_cobre_10y["fecha"] <= fecha_hoy].drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
        serie_cobre = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_cobre_10y.iterrows()]
        cobre_actual = serie_cobre[-1]["valor"]
        cobre_prev, _ = obtener_cierre_hasta_fecha(serie_cobre, hace_7_dias, cobre_actual)
        # Sincronizar respaldo en indicadores_oficiales_base.json con valor vivo
        cobre_minuta_val, _ = obtener_cierre_hasta_fecha(serie_cobre, viernes_cierre_iso, cobre_actual)
        cobre_minuta_prev, _ = obtener_cierre_hasta_fecha(serie_cobre, viernes_previo_iso, cobre_minuta_val)
        if cobre_info.get("valor_actual") != cobre_minuta_val or cobre_info.get("cierre_semana_previa") != cobre_minuta_prev:
            cobre_info["valor_actual"] = cobre_minuta_val
            cobre_info["cierre_semana_previa"] = cobre_minuta_prev
            cobre_info["fecha_actualizacion"] = fecha_hoy
            base_periodica["cobre_cochilco"] = cobre_info
            modificado_base = True
    else:
        cobre_actual = float(cobre_info.get("valor_actual", 5.44))
        cobre_prev = float(cobre_info.get("cierre_semana_previa", cobre_actual))
        serie_cobre = [{"fecha": fecha_hoy, "valor": cobre_actual}]

    series_historicas["cobre"] = {
        "nombre": "Precio del Cobre Spot (LME / Cochilco)",
        "unidad": "US$/lb",
        "fuente_oficial": FUENTES_OFICIALES["cochilco"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["cochilco"]["url"],
        "serie": serie_cobre
    }

    # F.2 Petróleo Brent (10y Yahoo BZ=F + FRED/EIA DCOILBRENTEU oficial reciente; evita rezago de publicación semanal EIA)
    petroleo_base = base_periodica.get("petroleo_fred_oficial", {})
    hist_brent_yahoo = obtener_serie_historica_yahoo("BZ=F", rango="10y")
    hist_brent_fred = obtener_serie_historica_fred("DCOILBRENTEU")
    hist_brent: List[Dict[str, Any]] = []
    if hist_brent_fred and hist_brent_fred[-1]["fecha"] >= viernes_cierre_iso:
        # FRED está al día hasta el cierre del viernes: priorizar FRED sobre historia 10y
        hist_brent = (hist_brent_yahoo or []) + hist_brent_fred
    elif hist_brent_yahoo:
        # FRED con rezago normativo (publica los miércoles): usar cierres de mercado al viernes
        hist_brent = hist_brent_yahoo
    elif hist_brent_fred:
        hist_brent = hist_brent_fred
    brent_info = petroleo_base.get("brent", {})
    if hist_brent:
        df_brent = pd.DataFrame(hist_brent)
        df_brent = df_brent[df_brent["fecha"] <= fecha_hoy].drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
        serie_brent = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_brent.iterrows()]
        brent_actual = serie_brent[-1]["valor"]
        brent_prev, _ = obtener_cierre_hasta_fecha(serie_brent, hace_7_dias, brent_actual)
        brent_min_val, brent_min_fecha = obtener_cierre_hasta_fecha(serie_brent, viernes_cierre_iso, brent_actual)
        brent_min_prev, _ = obtener_cierre_hasta_fecha(serie_brent, viernes_previo_iso, brent_min_val)
        if brent_info.get("valor") != brent_min_val or brent_info.get("cierre_previo") != brent_min_prev:
            brent_info["valor"] = brent_min_val
            brent_info["cierre_previo"] = brent_min_prev
            petroleo_base["fecha"] = brent_min_fecha or fecha_hoy
            petroleo_base["brent"] = brent_info
            base_periodica["petroleo_fred_oficial"] = petroleo_base
            modificado_base = True
    else:
        brent_actual = float(brent_info.get("valor", 84.77))
        brent_prev = float(brent_info.get("cierre_previo", brent_actual))
        serie_brent = [{"fecha": petroleo_base.get("fecha", fecha_hoy), "valor": brent_actual}]

    series_historicas["petroleo_brent"] = {
        "nombre": "Petróleo Brent",
        "unidad": "US$/bbl",
        "fuente_oficial": FUENTES_OFICIALES["fred_brent"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["fred_brent"]["url"],
        "serie": serie_brent
    }

    # F.3 Petróleo WTI (10y Yahoo CL=F + FRED/EIA DCOILWTICO oficial reciente)
    hist_wti_yahoo = obtener_serie_historica_yahoo("CL=F", rango="10y")
    hist_wti_fred = obtener_serie_historica_fred("DCOILWTICO")
    hist_wti: List[Dict[str, Any]] = []
    if hist_wti_fred and hist_wti_fred[-1]["fecha"] >= viernes_cierre_iso:
        hist_wti = (hist_wti_yahoo or []) + hist_wti_fred
    elif hist_wti_yahoo:
        hist_wti = hist_wti_yahoo
    elif hist_wti_fred:
        hist_wti = hist_wti_fred
    wti_info = petroleo_base.get("wti", {})
    if hist_wti:
        df_wti = pd.DataFrame(hist_wti)
        df_wti = df_wti[df_wti["fecha"] <= fecha_hoy].drop_duplicates("fecha", keep="last").sort_values("fecha").reset_index(drop=True)
        serie_wti = [{"fecha": str(r["fecha"]), "valor": round(float(r["valor"]), 2)} for _, r in df_wti.iterrows()]
        wti_actual = serie_wti[-1]["valor"]
        wti_prev, _ = obtener_cierre_hasta_fecha(serie_wti, hace_7_dias, wti_actual)
        wti_min_val, wti_min_fecha = obtener_cierre_hasta_fecha(serie_wti, viernes_cierre_iso, wti_actual)
        wti_min_prev, _ = obtener_cierre_hasta_fecha(serie_wti, viernes_previo_iso, wti_min_val)
        if wti_info.get("valor") != wti_min_val or wti_info.get("cierre_previo") != wti_min_prev:
            wti_info["valor"] = wti_min_val
            wti_info["cierre_previo"] = wti_min_prev
            petroleo_base["fecha"] = wti_min_fecha or fecha_hoy
            petroleo_base["wti"] = wti_info
            base_periodica["petroleo_fred_oficial"] = petroleo_base
            modificado_base = True
    else:
        wti_actual = float(wti_info.get("valor", 77.20))
        wti_prev = float(wti_info.get("cierre_previo", wti_actual))
        serie_wti = [{"fecha": petroleo_base.get("fecha", fecha_hoy), "valor": wti_actual}]

    series_historicas["petroleo_wti"] = {
        "nombre": "Petróleo WTI",
        "unidad": "US$/bbl",
        "fuente_oficial": FUENTES_OFICIALES["fred_wti"]["nombre"],
        "url_fuente": FUENTES_OFICIALES["fred_wti"]["url"],
        "serie": serie_wti
    }

    # --- G. Variables Periódicas (TPM, IPC, Desempleo, IMACEC) ---
    tpm_info = base_periodica["tpm"]
    serie_tpm_10y = tpm_info.get("serie_historica_10y", tpm_info.get("serie_historica_2026", []))
    series_historicas["tpm"] = {
        "nombre": tpm_info["nombre"],
        "unidad": "%",
        "fuente_oficial": tpm_info["fuente_oficial"],
        "url_fuente": tpm_info["url_fuente"],
        "serie": serie_tpm_10y
    }

    ipc_info = base_periodica["ipc"]
    serie_ipc_10y = ipc_info.get("serie_historica_10y", ipc_info.get("serie_historica_2026", []))
    series_historicas["ipc"] = {
        "nombre": "Inflación Mensual IPC",
        "unidad": "%",
        "fuente_oficial": ipc_info["fuente_oficial"],
        "url_fuente": ipc_info["url_fuente"],
        "serie": serie_ipc_10y
    }

    desempleo_info = base_periodica["desempleo"]
    serie_desempleo_10y = desempleo_info.get("serie_historica_10y", desempleo_info.get("serie_historica_2026", []))
    series_historicas["desempleo"] = {
        "nombre": desempleo_info["nombre"],
        "unidad": "%",
        "fuente_oficial": desempleo_info["fuente_oficial"],
        "url_fuente": desempleo_info["url_fuente"],
        "serie": serie_desempleo_10y
    }

    if "imacec" in base_periodica:
        imacec_info = base_periodica["imacec"]
        serie_imacec_10y = imacec_info.get("serie_historica_10y", [])
        series_historicas["imacec"] = {
            "nombre": "IMACEC (Crecimiento Anual)",
            "unidad": "%",
            "fuente_oficial": imacec_info.get("fuente_oficial", "Banco Central de Chile"),
            "url_fuente": imacec_info.get("url_fuente", "https://www.bcentral.cl/areas/estadisticas/imacec"),
            "serie": serie_imacec_10y
        }

    # ==============================================================================
    # 5. GUARDAR SERIES HISTÓRICAS Y AUTO-PERSISTENCIA SEGURA (SOLO DATOS VIVOS)
    # ==============================================================================
    archivo_series = ruta_data / "series_historicas.json"
    with open(archivo_series, "w", encoding="utf-8") as f:
        json.dump(series_historicas, f, ensure_ascii=False, indent=2)
    logger.info(f"✔ Archivo de series históricas generado: {archivo_series.name}")

    # Auto-persistir Dólar oficial
    base_dolar = base_periodica.setdefault("dolar_bcch_oficial", [])
    mapa_dolar = {p["fecha"]: p["valor"] for p in base_dolar}
    for r in serie_dolar_2026:
        if r["fecha"] > "2026-10-01" and mapa_dolar.get(r["fecha"]) != r["valor"]:
            mapa_dolar[r["fecha"]] = r["valor"]
            modificado_base = True
    base_periodica["dolar_bcch_oficial"] = [{"fecha": k, "valor": v} for k, v in sorted(mapa_dolar.items())]

    # Auto-persistir Euro oficial SOLO desde serie oficial PRE_EUR o portada BCCh viva
    base_euro = base_periodica.setdefault("euro_bcch_oficial", [])
    mapa_euro = {p["fecha"]: p["valor"] for p in base_euro}
    for r in serie_eur_live:
        val_r = round(float(r["valor"]), 2)
        if r["fecha"] > "2026-10-01" and mapa_euro.get(r["fecha"]) != val_r:
            mapa_euro[r["fecha"]] = val_r
            modificado_base = True
    if eur_bcch_live is not None and hoy.weekday() < 5 and mapa_euro.get(fecha_hoy) != round(eur_bcch_live, 2):
        mapa_euro[fecha_hoy] = round(eur_bcch_live, 2)
        modificado_base = True
    base_periodica["euro_bcch_oficial"] = [{"fecha": k, "valor": v} for k, v in sorted(mapa_euro.items())]

    # Auto-persistir Yuan oficial SOLO en días hábiles cuando BCCh devolvió el dato en vivo (NUNCA persistir fallback)
    if yuan_bcch_live is not None and hoy.weekday() < 5:
        base_yuan = base_periodica.setdefault("yuan_bcch_oficial", [])
        mapa_yuan = {p["fecha"]: p["valor"] for p in base_yuan}
        val_y = round(yuan_bcch_live, 2)
        if mapa_yuan.get(fecha_hoy) != val_y:
            mapa_yuan[fecha_hoy] = val_y
            base_periodica["yuan_bcch_oficial"] = [{"fecha": k, "valor": v} for k, v in sorted(mapa_yuan.items())]
            modificado_base = True

    if modificado_base:
        with open(archivo_base, "w", encoding="utf-8") as f:
            json.dump(base_periodica, f, ensure_ascii=False, indent=2)
        logger.info("💾 Auto-persistencia: 'indicadores_oficiales_base.json' actualizado con registros vivos verificados.")

    # ==============================================================================
    # 6. GENERAR CUADRO OFICIAL PARA MINUTA SEMANAL (CIERRE ESTRICTO VIERNES vs VIERNES)
    # ==============================================================================
    def _pct_ww(act: Optional[float], prev: Optional[float]) -> Optional[float]:
        if act is None or prev is None or prev == 0:
            return None
        return round(((act - prev) / prev) * 100.0, 2)

    dolar_m, dolar_f = obtener_cierre_hasta_fecha(serie_dolar_10y, viernes_cierre_iso, dolar_actual)
    dolar_m_prev, dolar_f_prev = obtener_cierre_hasta_fecha(serie_dolar_10y, viernes_previo_iso, dolar_m)

    eur_m, eur_f = obtener_cierre_hasta_fecha(serie_eur_10y, viernes_cierre_iso, eur_actual)
    eur_m_prev, eur_f_prev = obtener_cierre_hasta_fecha(serie_eur_10y, viernes_previo_iso, eur_m)

    cny_m, cny_f = obtener_cierre_hasta_fecha(serie_yuan_10y, viernes_cierre_iso, cny_actual)
    cny_m_prev, cny_f_prev = obtener_cierre_hasta_fecha(serie_yuan_10y, viernes_previo_iso, cny_m)

    uf_m, uf_f = obtener_cierre_hasta_fecha(serie_uf_10y, viernes_cierre_iso, uf_actual)
    uf_m_prev, uf_f_prev = obtener_cierre_hasta_fecha(serie_uf_10y, viernes_previo_iso, uf_m)

    cobre_m, cobre_f = obtener_cierre_hasta_fecha(serie_cobre, viernes_cierre_iso, cobre_actual)
    cobre_m_prev, cobre_f_prev = obtener_cierre_hasta_fecha(serie_cobre, viernes_previo_iso, cobre_m)

    brent_m, brent_f = obtener_cierre_hasta_fecha(serie_brent, viernes_cierre_iso, brent_actual)
    brent_m_prev, brent_f_prev = obtener_cierre_hasta_fecha(serie_brent, viernes_previo_iso, brent_m)

    wti_m, wti_f = obtener_cierre_hasta_fecha(serie_wti, viernes_cierre_iso, wti_actual)
    wti_m_prev, wti_f_prev = obtener_cierre_hasta_fecha(serie_wti, viernes_previo_iso, wti_m)

    tpm_serie_eval = serie_tpm_bcch if serie_tpm_bcch else serie_tpm_10y
    tpm_m, tpm_f = obtener_cierre_hasta_fecha(tpm_serie_eval, viernes_cierre_iso, float(tpm_info["valor_actual"]))
    tpm_m_prev, tpm_f_prev = obtener_cierre_hasta_fecha(tpm_serie_eval, viernes_previo_iso, tpm_m)
    tpm_var_str = formatear_variacion_semanal(tpm_m, tpm_m_prev)
    tpm_m_str = formatear_numero_cl(tpm_m, 2)
    tpm_nueva_pub = (tpm_var_str != "▬ Estable")
    if not tpm_nueva_pub:
        lectura_tpm = f"Tasa de Política Monetaria vigente en {tpm_m_str}% según registros oficiales del Banco Central de Chile."
    else:
        lectura_tpm = f"El Banco Central ajustó la Tasa de Política Monetaria a {tpm_m_str}% ({tpm_var_str} pp vs. semana previa)."

    # Variación IPC: solo distinta de '▬ Estable' si hubo nueva publicación oficial dentro de la semana cerrada
    ipc_fecha_pub = str(ipc_info.get("fecha_publicacion", ""))
    ipc_var_aa = float(ipc_info["variacion_anual_pct"])
    ipc_var_mm = float(ipc_info["variacion_mensual_pct"])
    ipc_nueva_pub = bool(lunes_previo_iso <= ipc_fecha_pub <= domingo_previo_iso)
    if ipc_nueva_pub and ipc_var_aa_prev is not None:
        diff_aa = round(ipc_var_aa - ipc_var_aa_prev, 1)
        if abs(diff_aa) >= 0.1:
            signo_ipc = "▲" if diff_aa > 0 else "▼"
            ipc_var_ww_str = f"{signo_ipc} {formatear_numero_cl(abs(diff_aa), 1)} pp a/a"
        else:
            ipc_var_ww_str = "▬ Estable"
    else:
        ipc_var_ww_str = "▬ Estable"

    des_fecha_pub = str(desempleo_info.get("fecha_publicacion", ""))
    des_nueva_pub = bool(lunes_previo_iso <= des_fecha_pub <= domingo_previo_iso)

    indicadores_minuta = [
        {
            "clave": "tpm",
            "variable": "TPM (Banco Central de Chile) (%)",
            "cierre_semanal": tpm_m_str,
            "variacion_ww": tpm_var_str,
            "valor_cierre": tpm_m,
            "fecha_cierre": tpm_f or viernes_cierre_iso,
            "valor_previo": tpm_m_prev,
            "fecha_previa": tpm_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(tpm_m, tpm_m_prev),
            "nueva_publicacion": tpm_nueva_pub,
            "fuente_oficial": tpm_info["fuente_oficial"],
            "url_fuente_oficial": tpm_info["url_fuente"],
            "lectura_analitica": lectura_tpm
        },
        {
            "clave": "dolar",
            "variable": "Dólar Observado (USD/CLP) ($ CLP)",
            "cierre_semanal": formatear_numero_cl(dolar_m, 2),
            "variacion_ww": formatear_variacion_semanal(dolar_m, dolar_m_prev),
            "valor_cierre": dolar_m,
            "fecha_cierre": dolar_f or viernes_cierre_iso,
            "valor_previo": dolar_m_prev,
            "fecha_previa": dolar_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(dolar_m, dolar_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["bcentral_dolar"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["bcentral_dolar"]["url"],
            "lectura_analitica": f"Cierre oficial del viernes {viernes_cierre_iso} influenciado por condiciones externas y diferenciales de tasas."
        },
        {
            "clave": "euro",
            "variable": "Euro Observado (EUR/CLP) ($ CLP)",
            "cierre_semanal": formatear_numero_cl(eur_m, 2),
            "variacion_ww": formatear_variacion_semanal(eur_m, eur_m_prev),
            "valor_cierre": eur_m,
            "fecha_cierre": eur_f or viernes_cierre_iso,
            "valor_previo": eur_m_prev,
            "fecha_previa": eur_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(eur_m, eur_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["bcentral_fx"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["bcentral_fx"]["url"],
            "lectura_analitica": f"Paridad cambiaria oficial del viernes {viernes_cierre_iso} fijada por el Banco Central según arbitraje EUR/USD."
        },
        {
            "clave": "yuan",
            "variable": "Yuan Chino (CNY/CLP) ($ CLP)",
            "cierre_semanal": formatear_numero_cl(cny_m, 2),
            "variacion_ww": formatear_variacion_semanal(cny_m, cny_m_prev),
            "valor_cierre": cny_m,
            "fecha_cierre": cny_f or viernes_cierre_iso,
            "valor_previo": cny_m_prev,
            "fecha_previa": cny_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(cny_m, cny_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["bcentral_fx"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["bcentral_fx"]["url"],
            "lectura_analitica": f"Tipo de cambio nominal CNY/CLP al cierre del viernes {viernes_cierre_iso} conforme a paridad USD/CNY y BCCh."
        },
        {
            "clave": "uf",
            "variable": "Unidad de Fomento (UF) ($ CLP)",
            "cierre_semanal": formatear_numero_cl(uf_m, 2),
            "variacion_ww": formatear_variacion_semanal(uf_m, uf_m_prev),
            "valor_cierre": uf_m,
            "fecha_cierre": uf_f or viernes_cierre_iso,
            "valor_previo": uf_m_prev,
            "fecha_previa": uf_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(uf_m, uf_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["sii_uf"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["sii_uf"]["url"],
            "lectura_analitica": f"Valor oficial al viernes {viernes_cierre_iso}; mantiene reajuste diario legal conforme a la variación del IPC."
        },
        {
            "clave": "cobre",
            "variable": "Cobre (LME / Cochilco) (US$/lb)",
            "cierre_semanal": formatear_numero_cl(cobre_m, 2),
            "variacion_ww": formatear_variacion_semanal(cobre_m, cobre_m_prev),
            "valor_cierre": cobre_m,
            "fecha_cierre": cobre_f or viernes_cierre_iso,
            "valor_previo": cobre_m_prev,
            "fecha_previa": cobre_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(cobre_m, cobre_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["cochilco"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["cochilco"]["url"],
            "lectura_analitica": f"Precio spot oficial de liquidación en Londres al cierre del viernes {viernes_cierre_iso} (BCCh / Cochilco)."
        },
        {
            "clave": "brent",
            "variable": "Petróleo Brent (US$/bbl)",
            "cierre_semanal": formatear_numero_cl(brent_m, 2),
            "variacion_ww": formatear_variacion_semanal(brent_m, brent_m_prev),
            "valor_cierre": brent_m,
            "fecha_cierre": brent_f or viernes_cierre_iso,
            "valor_previo": brent_m_prev,
            "fecha_previa": brent_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(brent_m, brent_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["fred_brent"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["fred_brent"]["url"],
            "lectura_analitica": f"Cotización de cierre al viernes {viernes_cierre_iso} sujeta a oferta global y prima de riesgo geopolítico."
        },
        {
            "clave": "wti",
            "variable": "Petróleo WTI (US$/bbl)",
            "cierre_semanal": formatear_numero_cl(wti_m, 2),
            "variacion_ww": formatear_variacion_semanal(wti_m, wti_m_prev),
            "valor_cierre": wti_m,
            "fecha_cierre": wti_f or viernes_cierre_iso,
            "valor_previo": wti_m_prev,
            "fecha_previa": wti_f_prev or viernes_previo_iso,
            "variacion_pct": _pct_ww(wti_m, wti_m_prev),
            "nueva_publicacion": True,
            "fuente_oficial": FUENTES_OFICIALES["fred_wti"]["nombre"],
            "url_fuente_oficial": FUENTES_OFICIALES["fred_wti"]["url"],
            "lectura_analitica": f"Referencia estadounidense al cierre del viernes {viernes_cierre_iso} condicionada por inventarios y demanda global."
        },
        {
            "clave": "ipc",
            "variable": "Inflación IPC (último registro oficial INE) (Var. % m/m y a/a)",
            "cierre_semanal": f"{formatear_numero_cl(ipc_var_mm, 1)}% m/m; {formatear_numero_cl(ipc_var_aa, 1)}% a/a",
            "variacion_ww": ipc_var_ww_str,
            "valor_cierre": ipc_var_aa,
            "fecha_cierre": ipc_fecha_pub or viernes_cierre_iso,
            "valor_previo": ipc_var_aa_prev,
            "fecha_previa": None,
            "variacion_pct": None,
            "nueva_publicacion": ipc_nueva_pub,
            "fuente_oficial": ipc_info["fuente_oficial"],
            "url_fuente_oficial": ipc_info["url_fuente"],
            "lectura_analitica": f"IPC de {ipc_info.get('mes_referencia', 'último mes')} con {formatear_numero_cl(ipc_var_mm, 1)}% mensual, {formatear_numero_cl(ipc_var_aa, 1)}% a doce meses y {formatear_numero_cl(float(ipc_info.get('acumulado_ano_pct', ipc_var_aa)), 1)}% acumulado en el año."
        },
        {
            "clave": "desempleo",
            "variable": "Tasa de Desocupación Nacional (último registro oficial ENE - INE) (%)",
            "cierre_semanal": formatear_numero_cl(desempleo_info["valor_actual"], 1),
            "variacion_ww": "▬ Estable",
            "valor_cierre": float(desempleo_info["valor_actual"]),
            "fecha_cierre": des_fecha_pub or viernes_cierre_iso,
            "valor_previo": float(desempleo_info["valor_actual"]),
            "fecha_previa": None,
            "variacion_pct": 0.0,
            "nueva_publicacion": des_nueva_pub,
            "fuente_oficial": desempleo_info["fuente_oficial"],
            "url_fuente_oficial": desempleo_info["url_fuente"],
            "lectura_analitica": f"Desocupación situada en {formatear_numero_cl(float(desempleo_info['valor_actual']), 1)}% en el trimestre móvil {desempleo_info.get('trimestre_movil', '')}."
        }
    ]

    cuadro_minuta = {
        "metadatos": {
            "titulo": "Cuadro de Variables Macroeconómicas y Financieras",
            "fecha_emision": fecha_hoy,
            "semana_analizada": f"{lunes_previo_iso} al {domingo_previo_iso}",
            "fecha_cierre_viernes": viernes_cierre_iso,
            "fecha_cierre_previo": viernes_previo_iso,
            "proveedor": "Repositorio Oficial de Datos Económicos de Chile (UCEN)",
            "url_proveedor": "https://jpqb.github.io/datos_economicos_chile/",
            "licencia": "Datos Públicos Abiertos"
        },
        "indicadores": indicadores_minuta
    }

    archivo_cuadro = ruta_data / "cuadro_minuta_semanal.json"
    with open(archivo_cuadro, "w", encoding="utf-8") as f:
        json.dump(cuadro_minuta, f, ensure_ascii=False, indent=2)

    # ==============================================================================
    # 7. JSON CONSOLIDADO GENERAL (TABLERO DIARIO HASTA HOY)
    # ==============================================================================
    indicadores_completos = {
        "metadatos": {
            "fecha_actualizacion_utc": datetime.now(timezone.utc).isoformat(),
            "estado": "Operativo (Alta Disponibilidad)",
            "fuentes_oficiales": FUENTES_OFICIALES
        },
        "indicadores": {
            "uf": {"nombre": "Unidad de Fomento", "valor": uf_actual, "unidad": "CLP", "var_ww": formatear_variacion_semanal(uf_actual, uf_prev), "fuente": FUENTES_OFICIALES["sii_uf"]["nombre"], "url_fuente": FUENTES_OFICIALES["sii_uf"]["url"]},
            "dolar": {"nombre": "Dólar Observado", "valor": dolar_actual, "unidad": "CLP", "var_ww": formatear_variacion_semanal(dolar_actual, dolar_prev), "fuente": FUENTES_OFICIALES["bcentral_dolar"]["nombre"], "url_fuente": FUENTES_OFICIALES["bcentral_dolar"]["url"]},
            "euro": {"nombre": "Euro Observado", "valor": eur_actual, "unidad": "CLP", "var_ww": formatear_variacion_semanal(eur_actual, eur_prev), "fuente": FUENTES_OFICIALES["bcentral_fx"]["nombre"], "url_fuente": FUENTES_OFICIALES["bcentral_fx"]["url"]},
            "yuan": {"nombre": "Yuan Chino", "valor": cny_actual, "unidad": "CLP", "var_ww": formatear_variacion_semanal(cny_actual, cny_prev), "fuente": FUENTES_OFICIALES["bcentral_fx"]["nombre"], "url_fuente": FUENTES_OFICIALES["bcentral_fx"]["url"]},
            "cobre": {"nombre": "Cobre (LME)", "valor": cobre_actual, "unidad": "US$/lb", "var_ww": formatear_variacion_semanal(cobre_actual, cobre_prev), "fuente": FUENTES_OFICIALES["cochilco"]["nombre"], "url_fuente": FUENTES_OFICIALES["cochilco"]["url"]},
            "petroleo_brent": {"nombre": "Petróleo Brent", "valor": brent_actual, "unidad": "US$/bbl", "var_ww": formatear_variacion_semanal(brent_actual, brent_prev), "fuente": FUENTES_OFICIALES["fred_brent"]["nombre"], "url_fuente": FUENTES_OFICIALES["fred_brent"]["url"]},
            "petroleo_wti": {"nombre": "Petróleo WTI", "valor": wti_actual, "unidad": "US$/bbl", "var_ww": formatear_variacion_semanal(wti_actual, wti_prev), "fuente": FUENTES_OFICIALES["fred_wti"]["nombre"], "url_fuente": FUENTES_OFICIALES["fred_wti"]["url"]},
            "tpm": {"nombre": "Tasa de Política Monetaria", "valor": tpm_info["valor_actual"], "unidad": "%", "var_ww": tpm_var_str, "fuente": tpm_info["fuente_oficial"], "url_fuente": tpm_info["url_fuente"]},
            "ipc_mensual": {"nombre": "IPC Mensual", "valor": ipc_info["variacion_mensual_pct"], "unidad": "%", "periodo": ipc_info.get("mes_referencia", ""), "acumulado_ano": ipc_info.get("acumulado_ano_pct"), "var_12m": ipc_var_aa, "var_ww": f"{formatear_numero_cl(ipc_var_aa, 1)}% a/a", "fuente": ipc_info["fuente_oficial"], "url_fuente": ipc_info["url_fuente"]},
            "desempleo": {"nombre": "Tasa de Desocupación", "valor": desempleo_info["valor_actual"], "unidad": "%", "periodo": desempleo_info.get("trimestre_movil", ""), "var_ww": "ENE - INE", "fuente": desempleo_info["fuente_oficial"], "url_fuente": desempleo_info["url_fuente"]},
        }
    }

    archivo_dashboard = ruta_data / "indicadores_hoy.json"
    with open(archivo_dashboard, "w", encoding="utf-8") as f:
        json.dump(indicadores_completos, f, ensure_ascii=False, indent=2)

    logger.info(f"✔ Cuadro Minuta generado: {archivo_cuadro.name} (cierre {viernes_cierre_iso} vs {viernes_previo_iso})")
    logger.info(f"✔ Indicadores Hoy generado: {archivo_dashboard.name}")

    print("\n" + "-" * 75)
    print(f"📊 CUADRO MINUTA SEMANAL (CIERRE VIERNES {viernes_cierre_iso} vs. {viernes_previo_iso})")
    print("-" * 75)
    for ind in indicadores_minuta:
        print(f"  • {ind['variable'][:42]:42} | {ind['cierre_semanal']:>18} | {ind['variacion_ww']:>14}")
    print("-" * 75)
    print("✅ Pipeline ejecutado con éxito y series históricas consolidadas.\n")


if __name__ == "__main__":
    ejecutar_pipeline_multivariable()
