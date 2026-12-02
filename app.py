# -*- coding: utf-8 -*-
"""
LUMINA PRO — CRM & CASHBACK B2B2C (COSMÉTICOS PROFISSIONAIS)
Porta: 5800 | PWA Mobile-First + Desktop Executivo
Arquitetura: Dois Cofres Independentes + Estoque Virtual Anti-Fraude + Wallet Ledger Imutável
"""

import os
import io
import re
import csv
import random
import sqlite3
import math
import json
import unicodedata
from datetime import datetime, timedelta
from functools import wraps
from werkzeug.utils import secure_filename
from flask import (
    Flask, render_template, request, jsonify, redirect,
    url_for, session, flash, Response, send_from_directory
)

from init_db import init_database, DB_PATH, SCHEMA_DDL

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "static", "uploads", "evidencias")
os.makedirs(UPLOAD_DIR, exist_ok=True)

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024  # 12MB para fotos de alta resolução do celular
app.secret_key = "lumina_pro_cosmeticos_b2b2c_secret_2026"

# Garante banco criado ao iniciar
init_database(reset=False)


def _garantir_colunas_pagamento():
    conn = sqlite3.connect(DB_PATH)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(pedidos_b2b)").fetchall()]
    adicionou = False
    if "forma_pagamento" not in cols:
        conn.execute("ALTER TABLE pedidos_b2b ADD COLUMN forma_pagamento TEXT NOT NULL DEFAULT 'Boleto'")
        adicionou = True
    if "prazo_pagamento" not in cols:
        conn.execute("ALTER TABLE pedidos_b2b ADD COLUMN prazo_pagamento TEXT NOT NULL DEFAULT '30 dias'")
        adicionou = True
    if "parcelas" not in cols:
        conn.execute("ALTER TABLE pedidos_b2b ADD COLUMN parcelas INTEGER NOT NULL DEFAULT 1")
    if adicionou:
        # Popula condições realistas nos pedidos históricos existentes
        exemplos = [
            ("PIX", "À Vista"),
            ("Boleto", "30 dias"),
            ("Cartão", "45 dias"),
            ("Boleto", "90 dias"),
        ]
        ids = [r[0] for r in conn.execute("SELECT id FROM pedidos_b2b ORDER BY id ASC").fetchall()]
        for idx, pid in enumerate(ids):
            fp, pr = exemplos[idx % len(exemplos)]
            conn.execute("UPDATE pedidos_b2b SET forma_pagamento = ?, prazo_pagamento = ? WHERE id = ?", (fp, pr, pid))
    conn.commit()
    conn.close()


_garantir_colunas_pagamento()


# ==============================================================================
# HELPERS & FILTROS JINJA
# ==============================================================================

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_float(val, default=0.0):
    if val is None or str(val).strip() == "":
        return default
    s = str(val).strip().replace("R$", "").replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except Exception:
        return default


def _registrar_webhook(conn, destinatario, telefone, evento, mensagem):
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute("""
        INSERT INTO notificacoes_webhook (data_hora, canal, destinatario, telefone, evento, mensagem, status_envio)
        VALUES (?, 'WhatsApp / n8n', ?, ?, ?, ?, 'ENVIADO_SIMULADO')
    """, (agora, destinatario, telefone or "", evento, mensagem))


NIVEIS_DISTRIBUIDOR = [
    {"nome": "Bronze",   "min_un": 0,  "max_un": 14, "mult_sellout": 1.00, "pct_b2b": 5.0, "cor": "#b45309", "bg": "#fef3c7", "icone": "fa-medal",  "beneficio": "Bônus base Sell-Out + 5,0% no B2B"},
    {"nome": "Prata",    "min_un": 15, "max_un": 34, "mult_sellout": 1.20, "pct_b2b": 5.5, "cor": "#475569", "bg": "#f1f5f9", "icone": "fa-award",  "beneficio": "+20% no Bônus Sell-Out + 5,5% no B2B"},
    {"nome": "Ouro",     "min_un": 35, "max_un": 59, "mult_sellout": 1.40, "pct_b2b": 6.0, "cor": "#ca8a04", "bg": "#fef9c3", "icone": "fa-trophy", "beneficio": "+40% no Bônus Sell-Out + 6,0% no B2B + Frete Grátis"},
    {"nome": "Diamante", "min_un": 60, "max_un": 999999, "mult_sellout": 1.60, "pct_b2b": 7.0, "cor": "#0284c7", "bg": "#e0f2fe", "icone": "fa-gem",    "beneficio": "+60% no Bônus Sell-Out + 7,0% no B2B + Kit Vitrine"},
]


def calcular_nivel_distribuidor(conn, distribuidor_id):
    """Calcula ao vivo o nível progressivo (Bronze -> Prata -> Ouro -> Diamante) pelo volume B2C."""
    row = conn.execute(
        "SELECT COALESCE(SUM(COALESCE(quantidade, 1)), 0) FROM vendas_b2c WHERE distribuidor_id = ?",
        (distribuidor_id,)
    ).fetchone()
    un_b2c = int(row[0] or 0)

    atual_idx = 0
    for idx, nv in enumerate(NIVEIS_DISTRIBUIDOR):
        if un_b2c >= nv["min_un"]:
            atual_idx = idx

    atual = NIVEIS_DISTRIBUIDOR[atual_idx]
    if atual_idx + 1 < len(NIVEIS_DISTRIBUIDOR):
        prox = NIVEIS_DISTRIBUIDOR[atual_idx + 1]
        faltam = max(0, prox["min_un"] - un_b2c)
        faixa_tot = max(1, prox["min_un"] - atual["min_un"])
        progresso = min(100, round(((un_b2c - atual["min_un"]) / faixa_tot) * 100, 1))
        prox_nome = prox["nome"]
        prox_meta = prox["min_un"]
        prox_beneficio = prox["beneficio"]
    else:
        faltam = 0
        progresso = 100.0
        prox_nome = None
        prox_meta = atual["min_un"]
        prox_beneficio = "Nível Máximo Alcançado!"

    return {
        "nome": atual["nome"],
        "icone": atual["icone"],
        "cor": atual["cor"],
        "bg": atual["bg"],
        "unidades_b2c": un_b2c,
        "mult_sellout": atual["mult_sellout"],
        "bonus_extra_pct": int(round((atual["mult_sellout"] - 1.0) * 100)),
        "pct_b2b": atual["pct_b2b"],
        "beneficio": atual["beneficio"],
        "proximo_nome": prox_nome,
        "proximo_meta": prox_meta,
        "proximo_beneficio": prox_beneficio,
        "faltam_unidades": faltam,
        "progresso_pct": progresso,
    }


def calcular_estoque_preditivo_loja(conn, distribuidor_id):
    """
    Motor de IA Preditiva de Estoque & Ruptura por SKU (EWMA - Média Móvel Exponencial Ponderada):
    - Estoque Atual SKU = SUM(Sell-In pedidos_b2b_itens) - SUM(Sell-Out vendas_b2c)
    - Giro/Dia EWMA = 65% velocidade últimos 30 dias + 35% baseline 90 dias
    - Dias de Cobertura = Estoque Atual / Giro/Dia
    - Data Prevista de Ruptura = Hoje + Dias de Cobertura
    - Sugestão de Reposição IA = Qtde para 30 dias de segurança
    """
    hoje = datetime.now()
    dt30 = (hoje - timedelta(days=30)).strftime("%Y-%m-%d")
    dt90 = (hoje - timedelta(days=90)).strftime("%Y-%m-%d")

    prods = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY nome").fetchall()]

    sell_in_map = {
        r["produto_ean"]: int(r["q"] or 0)
        for r in conn.execute(
            "SELECT produto_ean, COALESCE(SUM(quantidade),0) as q FROM pedidos_b2b_itens WHERE distribuidor_id = ? GROUP BY produto_ean",
            (distribuidor_id,)
        ).fetchall()
    }
    sell_out_tot = {
        r["produto_ean"]: int(r["q"] or 0)
        for r in conn.execute(
            "SELECT produto_ean, COALESCE(SUM(COALESCE(quantidade,1)),0) as q FROM vendas_b2c WHERE distribuidor_id = ? GROUP BY produto_ean",
            (distribuidor_id,)
        ).fetchall()
    }
    sell_out_30 = {
        r["produto_ean"]: int(r["q"] or 0)
        for r in conn.execute(
            "SELECT produto_ean, COALESCE(SUM(COALESCE(quantidade,1)),0) as q FROM vendas_b2c WHERE distribuidor_id = ? AND substr(data_hora,1,10) >= ? GROUP BY produto_ean",
            (distribuidor_id, dt30)
        ).fetchall()
    }
    sell_out_90 = {
        r["produto_ean"]: int(r["q"] or 0)
        for r in conn.execute(
            "SELECT produto_ean, COALESCE(SUM(COALESCE(quantidade,1)),0) as q FROM vendas_b2c WHERE distribuidor_id = ? AND substr(data_hora,1,10) >= ? GROUP BY produto_ean",
            (distribuidor_id, dt90)
        ).fetchall()
    }

    itens_ia = []
    criticos = 0
    atencao = 0
    saudaveis = 0
    sug_qtd_total = 0
    sug_val_total = 0.0
    sug_itens_desc = []
    sug_payload = []

    for p in prods:
        ean = p["ean13"]
        comprado = sell_in_map.get(ean, 0)
        vendido = sell_out_tot.get(ean, 0)
        estq_atual = max(0, comprado - vendido)

        v30 = sell_out_30.get(ean, 0)
        v90 = sell_out_90.get(ean, 0)
        taxa_30 = v30 / 30.0
        taxa_90 = v90 / 90.0

        # EWMA ponderado (65% recente + 35% histórico) com piso realista para SKUs ativos
        vel_dia = round((0.65 * taxa_30) + (0.35 * taxa_90), 3)
        if vel_dia <= 0 and vendido > 0:
            vel_dia = round(max(0.08, vendido / 120.0), 3)
        elif vel_dia <= 0 and comprado > 0:
            vel_dia = 0.10

        # Tendência IA
        if taxa_30 > taxa_90 * 1.15 and v30 > 0:
            tendencia = "Acelerando"
        elif taxa_30 < taxa_90 * 0.80 and v90 > 0:
            tendencia = "Desacelerando"
        else:
            tendencia = "Estável"

        if estq_atual <= 0:
            dias_cob = 0.0
            data_rup = "RUPTURA IMEDIATA"
            risco = "RUPTURA"
            criticos += 1
        elif vel_dia > 0:
            dias_cob = round(estq_atual / vel_dia, 1)
            dias_int = min(365, int(round(dias_cob)))
            data_rup = (hoje + timedelta(days=dias_int)).strftime("%d/%m/%Y")
            if dias_cob <= 7.0:
                risco = "CRITICO"
                criticos += 1
            elif dias_cob <= 15.0:
                risco = "ATENCAO"
                atencao += 1
            else:
                risco = "SAUDAVEL"
                saudaveis += 1
        else:
            dias_cob = 99.0
            data_rup = "Sem giro recente"
            risco = "SAUDAVEL"
            saudaveis += 1

        # Sugestão IA para 30 dias de cobertura com segurança
        alvo_30d = max(8, int(math.ceil(max(vel_dia, 0.25) * 30)))
        sug_qtd = max(0, alvo_30d - estq_atual) if risco in ("RUPTURA", "CRITICO", "ATENCAO") else 0
        if sug_qtd > 0:
            sug_val = round(sug_qtd * float(p["preco_atacado"]), 2)
            sug_qtd_total += sug_qtd
            sug_val_total = round(sug_val_total + sug_val, 2)
            sug_itens_desc.append(f"{sug_qtd}x {p['sku']}")
            sug_payload.append({"ean": ean, "sku": p["sku"], "nome": p["nome"], "qtd": sug_qtd, "preco": float(p["preco_atacado"])})

        # Receita B2C em risco nos próximos 15 dias se ocorrer ruptura
        dias_descobertos = max(0.0, 15.0 - dias_cob) if risco in ("RUPTURA", "CRITICO", "ATENCAO") else 0.0
        vel_risco = vel_dia if vel_dia > 0 else (0.35 if risco == "RUPTURA" else 0.0)
        receita_risco_15d = round(dias_descobertos * vel_risco * float(p["preco_sugerido_b2c"]), 2)

        itens_ia.append({
            "sku": p["sku"],
            "ean13": ean,
            "nome": p["nome"],
            "linha": p["linha"],
            "preco_atacado": float(p["preco_atacado"]),
            "preco_b2c": float(p["preco_sugerido_b2c"]),
            "comprado_b2b": comprado,
            "vendido_b2c": vendido,
            "vendido_30d": v30,
            "estoque_atual": estq_atual,
            "vel_dia": round(vel_dia, 2),
            "tendencia": tendencia,
            "dias_cobertura": dias_cob,
            "data_ruptura": data_rup,
            "risco": risco,
            "sugestao_ia": sug_qtd,
            "receita_risco_15d": receita_risco_15d,
        })

    # Ordena pelos mais críticos (menor cobertura primeiro)
    itens_ia.sort(key=lambda x: (x["dias_cobertura"], -x["vel_dia"]))

    # Se a sugestão IA ficar perto de 50 un., sugere completar para 50 un. para destravar o Cashback B2B!
    falta_meta_50 = max(0, 50 - sug_qtd_total) if sug_qtd_total > 0 else 50
    resumo_ia = {
        "criticos": criticos,
        "atencao": atencao,
        "saudaveis": saudaveis,
        "sug_qtd_total": max(50, sug_qtd_total) if sug_qtd_total > 0 else 50,
        "sug_val_total": round(max(1350.0, sug_val_total), 2) if sug_qtd_total > 0 else 1450.00,
        "sug_qtd_real": sug_qtd_total,
        "sug_itens_resumo": " + ".join(sug_itens_desc) if sug_itens_desc else "Mix preventivo 50 un. (Shampoo + Pomada + Máscara)",
        "sug_payload_json": json.dumps(sug_payload),
        "falta_meta_50": falta_meta_50,
    }
    return itens_ia, resumo_ia


def obter_vendas_b2b_detalhadas(conn):
    """Retorna todas as vendas B2B detalhadas por Distribuidor x SKU com Valor Unit, Total, Desconto R$ e %."""
    rows = conn.execute("""
        SELECT
            i.*,
            d.codigo_loja,
            d.nome_fantasia AS distribuidor_nome,
            p.numero_pedido
        FROM pedidos_b2b_itens i
        JOIN distribuidores d ON i.distribuidor_id = d.id
        LEFT JOIN pedidos_b2b p ON i.pedido_id = p.id
        ORDER BY d.nome_fantasia ASC, i.valor_liquido DESC
    """).fetchall()
    return [dict(r) for r in rows]


@app.template_filter("moeda")
def moeda_filter(val):
    try:
        return f"{float(val or 0.0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "0,00"


@app.template_filter("intfmt")
def intfmt_filter(val):
    try:
        return f"{int(float(val or 0)):,}".replace(",", ".")
    except Exception:
        return "0"


@app.context_processor
def inject_globals():
    u_id = session.get("user_id")
    current_user = {
        "logged_in": bool(u_id),
        "id": u_id,
        "nome": session.get("user_name", "Visitante"),
        "login": session.get("user_login", ""),
        "perfil": session.get("user_perfil", ""),
        "distribuidor_id": session.get("distribuidor_id"),
        "cliente_final_id": session.get("cliente_final_id"),
    }
    stats = {"cofre1_pendente": 0.0, "cofre2_pendente": 0.0, "lojas_zeradas": 0, "pedidos_pendentes": 0}
    try:
        conn = get_db()
        r1 = conn.execute("SELECT COALESCE(SUM(saldo_b2b_master + saldo_sellout_master), 0), SUM(CASE WHEN estoque_virtual_sellout <= 0 THEN 1 ELSE 0 END) FROM distribuidores WHERE ativo = 1").fetchone()
        r2 = conn.execute("SELECT COALESCE(SUM(saldo_disponivel), 0) FROM carteiras_consumidor_loja").fetchone()
        try:
            r3 = conn.execute("SELECT COUNT(*) FROM pedidos_b2b WHERE status_pedido = 'AGUARDANDO_APROVACAO'").fetchone()
            stats["pedidos_pendentes"] = int(r3[0] or 0)
        except Exception:
            stats["pedidos_pendentes"] = 0
        stats["cofre1_pendente"] = round(float(r1[0] or 0.0), 2)
        stats["lojas_zeradas"] = int(r1[1] or 0)
        stats["cofre2_pendente"] = round(float(r2[0] or 0.0), 2)
        try:
            crit_tot = 0
            for dr in conn.execute("SELECT id FROM distribuidores WHERE ativo = 1").fetchall():
                sks, _ = calcular_estoque_preditivo_loja(conn, dr["id"])
                crit_tot += sum(1 for x in sks if x["risco"] in ("RUPTURA", "CRITICO"))
            stats["ruptura_criticos"] = crit_tot
        except Exception:
            stats["ruptura_criticos"] = 0
        conn.close()
    except Exception:
        pass
    return {"current_user": current_user, "global_stats": stats}


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "erro": "Sessão expirada. Faça login novamente."}), 401
            return redirect(url_for("login_view"))
        return f(*args, **kwargs)
    return wrapper


def master_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login_view"))
        if session.get("user_perfil") != "MASTER":
            flash("Acesso restrito ao perfil Fábrica (Master).", "danger")
            return redirect(url_for("home_router"))
        return f(*args, **kwargs)
    return wrapper


# ==============================================================================
# PWA ASSETS
# ==============================================================================

@app.route("/manifest.json")
def manifest_file():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "manifest.json")


@app.route("/service-worker.js")
def sw_file():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "service-worker.js", mimetype="application/javascript")


# ==============================================================================
# AUTENTICAÇÃO & TROCA RÁPIDA DE PERFIL (1-CLIQUE PARA DEMONSTRAÇÃO)
# ==============================================================================

def _set_user_session(user_row):
    session["user_id"] = user_row["id"]
    session["user_name"] = user_row["nome"]
    session["user_login"] = user_row["login"]
    session["user_perfil"] = user_row["perfil"]
    session["distribuidor_id"] = user_row["distribuidor_id"]
    session["cliente_final_id"] = user_row["cliente_final_id"]


def _redirect_for_perfil(perfil):
    if perfil == "MASTER":
        return redirect(url_for("dashboard_master"))
    elif perfil == "DISTRIBUIDOR":
        return redirect(url_for("portal_loja"))
    return redirect(url_for("app_consumidor"))


@app.route("/")
def home_router():
    if not session.get("user_id"):
        return redirect(url_for("login_view"))
    return _redirect_for_perfil(session.get("user_perfil"))


@app.route("/login", methods=["GET", "POST"])
def login_view():
    if request.method == "POST":
        login_in = (request.form.get("login") or "").strip().lower()
        senha_in = (request.form.get("senha") or "").strip()
        conn = get_db()
        user = conn.execute("SELECT * FROM usuarios WHERE lower(login) = ? AND senha = ? AND ativo = 1", (login_in, senha_in)).fetchone()
        conn.close()
        if not user:
            flash("Usuário ou senha inválidos. Use os botões de Acesso Rápido abaixo.", "danger")
            return redirect(url_for("login_view"))
        _set_user_session(user)
        return _redirect_for_perfil(user["perfil"])

    conn = get_db()
    kpis_pub = {
        "lojas": conn.execute("SELECT COUNT(*) FROM distribuidores WHERE ativo = 1").fetchone()[0],
        "produtos": conn.execute("SELECT COUNT(*) FROM produtos WHERE ativo = 1").fetchone()[0],
        "vendas_b2c": conn.execute("SELECT COUNT(*) FROM vendas_b2c").fetchone()[0],
    }
    conn.close()
    return render_template("login.html", kpis_pub=kpis_pub)


@app.route("/trocar-perfil/<login_alvo>")
def trocar_perfil(login_alvo):
    conn = get_db()
    user = conn.execute("SELECT * FROM usuarios WHERE lower(login) = ? AND ativo = 1", (login_alvo.lower(),)).fetchone()
    conn.close()
    if not user:
        flash("Perfil não encontrado.", "danger")
        return redirect(url_for("login_view"))
    _set_user_session(user)
    flash(f"Conectado como {user['nome']} ({user['perfil']}).", "success")
    return _redirect_for_perfil(user["perfil"])


@app.route("/logout")
def logout_view():
    session.clear()
    return redirect(url_for("login_view"))


# ==============================================================================
# PERFIL 1: FÁBRICA (MASTER) — VISÃO EXECUTIVA DOIS COFRES
# ==============================================================================

@app.route("/master")
@master_required
def dashboard_master():
    conn = get_db()
    distribuidores = [dict(r) for r in conn.execute("SELECT * FROM distribuidores ORDER BY (saldo_b2b_master + saldo_sellout_master) DESC").fetchall()]
    for d in distribuidores:
        d["saldo_total_master"] = round(float(d["saldo_b2b_master"] or 0) + float(d["saldo_sellout_master"] or 0), 2)
        d["tier"] = calcular_nivel_distribuidor(conn, d["id"])

    pedidos = [dict(r) for r in conn.execute("""
        SELECT p.*, d.nome_fantasia, d.codigo_loja
        FROM pedidos_b2b p JOIN distribuidores d ON p.distribuidor_id = d.id
        ORDER BY p.id DESC LIMIT 10
    """).fetchall()]

    vendas_b2c = [dict(r) for r in conn.execute("""
        SELECT v.*, d.nome_fantasia, d.codigo_loja, cf.nome as consumidor_nome
        FROM vendas_b2c v
        JOIN distribuidores d ON v.distribuidor_id = d.id
        JOIN clientes_finais cf ON v.cliente_final_id = cf.id
        ORDER BY v.id DESC LIMIT 10
    """).fetchall()]

    # KPIs COFRE 1 (Caixa da Fábrica -> Distribuidores)
    cofre1_b2b = round(sum(float(d["saldo_b2b_master"] or 0) for d in distribuidores), 2)
    cofre1_sellout = round(sum(float(d["saldo_sellout_master"] or 0) for d in distribuidores), 2)
    cofre1_total = round(cofre1_b2b + cofre1_sellout, 2)
    cofre1_pago = round(sum(float(d["total_pago_master"] or 0) for d in distribuidores), 2)
    estoque_virtual_total = sum(int(d["estoque_virtual_sellout"] or 0) for d in distribuidores)

    # KPIs COFRE 2 (Passivo EXCLUSIVO das Lojas -> Consumidores)
    r_c2 = conn.execute("SELECT COALESCE(SUM(saldo_disponivel),0), COALESCE(SUM(total_acumulado),0), COALESCE(SUM(total_resgatado),0) FROM carteiras_consumidor_loja").fetchone()
    cofre2_disp = round(float(r_c2[0] or 0), 2)
    cofre2_acum = round(float(r_c2[1] or 0), 2)
    cofre2_resg = round(float(r_c2[2] or 0), 2)

    # Faturamento B2B & Giro
    r_b2b = conn.execute("SELECT COALESCE(SUM(valor_total),0), COALESCE(SUM(quantidade_total),0), COUNT(*) FROM pedidos_b2b").fetchone()
    fat_b2b = round(float(r_b2b[0] or 0), 2)
    un_b2b = int(r_b2b[1] or 0)
    tot_vendas_b2c = conn.execute("SELECT COUNT(*) FROM vendas_b2c").fetchone()[0]

    # Gráfico: Sell-In vs Estoque Virtual & Saldo Cofre 1 por Distribuidor
    chart_data = {
        "lojas": [d["nome_fantasia"][:18] for d in distribuidores],
        "cofre1_b2b": [round(float(d["saldo_b2b_master"] or 0), 2) for d in distribuidores],
        "cofre1_sellout": [round(float(d["saldo_sellout_master"] or 0), 2) for d in distribuidores],
        "estoque_virtual": [int(d["estoque_virtual_sellout"] or 0) for d in distribuidores],
    }

    investimento_cashback = max(1.0, cofre1_total + cofre1_pago)
    r_b2c_tot = conn.execute("SELECT COALESCE(SUM(valor_venda),0), COALESCE(SUM(COALESCE(quantidade,1)),0) FROM vendas_b2c").fetchone()
    fat_b2c = round(float(r_b2c_tot[0] or 0), 2)
    un_b2c_tot = int(r_b2c_tot[1] or 0)
    roi_cashback = round((fat_b2b + fat_b2c) / investimento_cashback, 1)
    giro_sellout_pct = round(min(100.0, (un_b2c_tot / max(1, un_b2b)) * 100.0), 1)

    kpis = {
        "cofre1_b2b": cofre1_b2b,
        "cofre1_sellout": cofre1_sellout,
        "cofre1_total": cofre1_total,
        "cofre1_pago": cofre1_pago,
        "cofre2_disp": cofre2_disp,
        "cofre2_acum": cofre2_acum,
        "cofre2_resg": cofre2_resg,
        "fat_b2b": fat_b2b,
        "fat_b2c": fat_b2c,
        "un_b2b": un_b2b,
        "un_b2c": un_b2c_tot,
        "roi_cashback": roi_cashback,
        "giro_sellout_pct": giro_sellout_pct,
        "estoque_virtual_total": estoque_virtual_total,
        "tot_vendas_b2c": tot_vendas_b2c,
    }
    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY nome").fetchall()]
    itens_b2b = obter_vendas_b2b_detalhadas(conn)

    # Radar Global de Ruptura de toda a Rede de Distribuidores (para a Fábrica agir proativamente!)
    alertas_ruptura_rede = []
    for d in distribuidores:
        skus_d, _ = calcular_estoque_preditivo_loja(conn, d["id"])
        for sk in skus_d:
            if sk["risco"] in ("RUPTURA", "CRITICO", "ATENCAO"):
                alertas_ruptura_rede.append({
                    "distribuidor_id": d["id"],
                    "codigo_loja": d["codigo_loja"],
                    "distribuidor_nome": d["nome_fantasia"],
                    "whatsapp": d["whatsapp"],
                    **sk,
                })
    alertas_ruptura_rede.sort(key=lambda x: x["dias_cobertura"])

    conn.close()
    return render_template(
        "dashboard_master.html",
        kpis=kpis,
        distribuidores=distribuidores,
        pedidos=pedidos,
        vendas_b2c=vendas_b2c,
        produtos=produtos,
        chart_data=chart_data,
        niveis_tabela=NIVEIS_DISTRIBUIDOR,
        itens_b2b=itens_b2b,
        alertas_ruptura_rede=alertas_ruptura_rede,
    )


@app.route("/master/pedidos-b2b")
@master_required
def pedidos_b2b_view():
    conn = get_db()
    distribuidores = [dict(r) for r in conn.execute("SELECT * FROM distribuidores WHERE ativo = 1 ORDER BY nome_fantasia").fetchall()]
    for d in distribuidores:
        d["tier"] = calcular_nivel_distribuidor(conn, d["id"])
    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY nome").fetchall()]
    pedidos = [dict(r) for r in conn.execute("""
        SELECT p.*, d.nome_fantasia, d.codigo_loja
        FROM pedidos_b2b p JOIN distribuidores d ON p.distribuidor_id = d.id
        ORDER BY p.id DESC
    """).fetchall()]
    conn.close()
    return render_template("pedidos_b2b.html", distribuidores=distribuidores, produtos=produtos, pedidos=pedidos)


@app.route("/master/distribuidores")
@master_required
def distribuidores_view():
    conn = get_db()
    distribuidores = [dict(r) for r in conn.execute("SELECT * FROM distribuidores ORDER BY nome_fantasia").fetchall()]
    for d in distribuidores:
        d["saldo_total_master"] = round(float(d["saldo_b2b_master"] or 0) + float(d["saldo_sellout_master"] or 0), 2)
        c2 = conn.execute("SELECT COALESCE(SUM(saldo_disponivel),0), COUNT(*) FROM carteiras_consumidor_loja WHERE distribuidor_id = ?", (d["id"],)).fetchone()
        d["cofre2_passivo_loja"] = round(float(c2[0] or 0), 2)
        d["consumidores_ativos"] = int(c2[1] or 0)
        d["tier"] = calcular_nivel_distribuidor(conn, d["id"])
    conn.close()
    return render_template("distribuidores.html", distribuidores=distribuidores)


@app.route("/master/catalogo")
@master_required
def catalogo_view():
    conn = get_db()
    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos ORDER BY linha, nome").fetchall()]
    conn.close()
    return render_template("catalogo.html", produtos=produtos)


@app.route("/master/auditoria")
@master_required
def auditoria_sql_view():
    cofre_f = request.args.get("cofre", "TODOS")
    conn = get_db()
    if cofre_f in ("COFRE_1_MASTER_LOJA", "COFRE_2_LOJA_CONSUMIDOR"):
        ledger = [dict(r) for r in conn.execute("SELECT * FROM wallet_ledger WHERE cofre = ? ORDER BY id DESC", (cofre_f,)).fetchall()]
    else:
        ledger = [dict(r) for r in conn.execute("SELECT * FROM wallet_ledger ORDER BY id DESC").fetchall()]
    notifs = [dict(r) for r in conn.execute("SELECT * FROM notificacoes_webhook ORDER BY id DESC LIMIT 30").fetchall()]
    conn.close()
    return render_template("auditoria_sql.html", ledger=ledger, notifs=notifs, schema_ddl=SCHEMA_DDL, cofre_atual=cofre_f)


# ==============================================================================
# PERFIL 2: DISTRIBUIDOR / LOJA / BARBEARIA
# ==============================================================================

@app.route("/loja")
@login_required
def portal_loja():
    conn = get_db()
    dist_id = request.args.get("dist_id", type=int) or session.get("distribuidor_id") or 1
    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not loja:
        loja = conn.execute("SELECT * FROM distribuidores ORDER BY id LIMIT 1").fetchone()
    loja = dict(loja)
    loja["saldo_total_master"] = round(float(loja["saldo_b2b_master"] or 0) + float(loja["saldo_sellout_master"] or 0), 2)
    tier_loja = calcular_nivel_distribuidor(conn, loja["id"])

    todas_lojas = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia FROM distribuidores ORDER BY nome_fantasia").fetchall()]
    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY nome").fetchall()]

    # Consumidores com cashback travado NESTA LOJA (COFRE 2)
    carteiras_loja = [dict(r) for r in conn.execute("""
        SELECT c.*, cf.nome as consumidor_nome, cf.whatsapp, cf.cpf
        FROM carteiras_consumidor_loja c
        JOIN clientes_finais cf ON c.cliente_final_id = cf.id
        WHERE c.distribuidor_id = ?
        ORDER BY c.saldo_disponivel DESC
    """, (loja["id"],)).fetchall()]
    total_cofre2_loja = round(sum(float(x["saldo_disponivel"] or 0) for x in carteiras_loja), 2)

    pedidos_loja_all = [dict(r) for r in conn.execute("SELECT * FROM pedidos_b2b WHERE distribuidor_id = ? ORDER BY id DESC", (loja["id"],)).fetchall()]
    pedidos_loja = pedidos_loja_all[:10]
    vendas_loja_all = [dict(r) for r in conn.execute("""
        SELECT v.*, cf.nome as consumidor_nome, p.sku
        FROM vendas_b2c v
        JOIN clientes_finais cf ON v.cliente_final_id = cf.id
        LEFT JOIN produtos p ON v.produto_ean = p.ean13
        WHERE v.distribuidor_id = ?
        ORDER BY v.id DESC
    """, (loja["id"],)).fetchall()]
    vendas_loja = vendas_loja_all[:12]
    ledger_loja_all = [dict(r) for r in conn.execute("""
        SELECT * FROM wallet_ledger
        WHERE (entidade_tipo = 'DISTRIBUIDOR' AND entidade_id = ?) OR loja_referencia = ?
        ORDER BY id DESC
    """, (loja["id"], loja["codigo_loja"])).fetchall()]
    ledger_loja = ledger_loja_all[:20]

    # Matriz Mês a Mês do Extrato (JAN..DEZ + VALOR TOTAL) agrupada por Evento
    meses_meta = [
        ("01", "JAN"), ("02", "FEV"), ("03", "MAR"), ("04", "ABR"),
        ("05", "MAI"), ("06", "JUN"), ("07", "JUL"), ("08", "AGO"),
        ("09", "SET"), ("10", "OUT"), ("11", "NOV"), ("12", "DEZ"),
    ]
    evento_labels = {
        "CREDITO_B2B_5PCT": "Cashback Atacado B2B (Fábrica → Loja)",
        "CREDITO_SELLOUT": "Bônus Giro Sell-Out (Fábrica → Loja)",
        "CREDITO_B2C_LOJA": "Cashback Fidelidade (Loja → Consumidor)",
        "RESGATE_BALCAO": "Desconto Aplicado no Balcão",
        "LIQUIDACAO_PIX": "Liquidação Recebida via PIX",
        "LIQUIDACAO_DINHEIRO": "Liquidação Recebida em Dinheiro",
    }
    matriz_ev = {}
    totais_mes = {m_cod: 0.0 for m_cod, _ in meses_meta}
    meses_com_mov = set()
    for lg in ledger_loja_all:
        ev = lg.get("tipo_evento") or "OUTROS"
        dt_s = str(lg.get("data_hora") or "")
        m_cod = dt_s[5:7] if len(dt_s) >= 7 else "12"
        if m_cod not in totais_mes:
            m_cod = "12"
        val = float(lg.get("valor") or 0.0)
        if ev not in matriz_ev:
            matriz_ev[ev] = {
                "evento": ev,
                "descricao": evento_labels.get(ev, "Movimentação Financeira"),
                "meses": {mc: 0.0 for mc, _ in meses_meta},
                "total": 0.0,
                "qtd": 0,
            }
        matriz_ev[ev]["meses"][m_cod] = round(matriz_ev[ev]["meses"][m_cod] + val, 2)
        matriz_ev[ev]["total"] = round(matriz_ev[ev]["total"] + val, 2)
        matriz_ev[ev]["qtd"] += 1
        totais_mes[m_cod] = round(totais_mes[m_cod] + val, 2)
        meses_com_mov.add(m_cod)

    extrato_mes_a_mes = {
        "ano": datetime.now().year,
        "meses": meses_meta,
        "meses_ativos": sorted(list(meses_com_mov)),
        "linhas": list(matriz_ev.values()),
        "totais_mes": totais_mes,
        "total_geral": round(sum(totais_mes.values()), 2),
    }

    # Matriz Mês a Mês de Vendas B2C Validadas na Loja (por Produto / SKU × JAN..DEZ + TOTAL)
    matriz_v = {}
    v_tot_bonus = {m_cod: 0.0 for m_cod, _ in meses_meta}
    v_tot_qtd = {m_cod: 0 for m_cod, _ in meses_meta}
    v_tot_val = {m_cod: 0.0 for m_cod, _ in meses_meta}
    v_meses_ativos = set()
    for vd in vendas_loja_all:
        pnome = vd.get("produto_nome") or "Produto Oficial"
        psku = vd.get("sku") or vd.get("produto_ean") or "SKU"
        dt_s = str(vd.get("data_hora") or "")
        m_cod = dt_s[5:7] if len(dt_s) >= 7 else "12"
        if m_cod not in v_tot_bonus:
            m_cod = "12"
        b_val = float(vd.get("bonus_master_loja") or 0.0)
        q_val = int(vd.get("quantidade") or 1)
        f_val = float(vd.get("valor_venda") or 0.0)
        if pnome not in matriz_v:
            matriz_v[pnome] = {
                "produto": pnome,
                "sku": psku,
                "bonus": {mc: 0.0 for mc, _ in meses_meta},
                "qtd": {mc: 0 for mc, _ in meses_meta},
                "valor": {mc: 0.0 for mc, _ in meses_meta},
                "total_bonus": 0.0,
                "total_qtd": 0,
                "total_valor": 0.0,
            }
        matriz_v[pnome]["bonus"][m_cod] = round(matriz_v[pnome]["bonus"][m_cod] + b_val, 2)
        matriz_v[pnome]["qtd"][m_cod] += q_val
        matriz_v[pnome]["valor"][m_cod] = round(matriz_v[pnome]["valor"][m_cod] + f_val, 2)
        matriz_v[pnome]["total_bonus"] = round(matriz_v[pnome]["total_bonus"] + b_val, 2)
        matriz_v[pnome]["total_qtd"] += q_val
        matriz_v[pnome]["total_valor"] = round(matriz_v[pnome]["total_valor"] + f_val, 2)
        v_tot_bonus[m_cod] = round(v_tot_bonus[m_cod] + b_val, 2)
        v_tot_qtd[m_cod] += q_val
        v_tot_val[m_cod] = round(v_tot_val[m_cod] + f_val, 2)
        v_meses_ativos.add(m_cod)

    vendas_linhas = sorted(matriz_v.values(), key=lambda x: x["total_bonus"], reverse=True)
    vendas_mes_a_mes = {
        "ano": datetime.now().year,
        "meses": meses_meta,
        "meses_ativos": sorted(list(v_meses_ativos)),
        "linhas": vendas_linhas,
        "totais_bonus": v_tot_bonus,
        "totais_qtd": v_tot_qtd,
        "totais_valor": v_tot_val,
        "total_bonus_geral": round(sum(v_tot_bonus.values()), 2),
        "total_qtd_geral": sum(v_tot_qtd.values()),
        "total_valor_geral": round(sum(v_tot_val.values()), 2),
    }

    # Matriz Mês a Mês de Meus Pedidos Enviados para a Fábrica (por Status × JAN..DEZ + TOTAL)
    status_labels_p = {
        "AGUARDANDO_APROVACAO": ("Aguardando Fábrica", "#b45309"),
        "FATURADO": ("Aprovado / Faturado", "#1d4ed8"),
        "EM_TRANSPORTE": ("Em Transporte", "#0369a1"),
        "ENTREGUE": ("Entregue", "#059669"),
        "RECUSADO": ("Recusado", "#dc2626"),
    }
    matriz_p = {}
    p_tot_val = {m_cod: 0.0 for m_cod, _ in meses_meta}
    p_tot_cb = {m_cod: 0.0 for m_cod, _ in meses_meta}
    p_tot_qtd = {m_cod: 0 for m_cod, _ in meses_meta}
    p_meses_ativos = set()
    for pd in pedidos_loja_all:
        st = (pd.get("status_pedido") or "FATURADO").upper()
        st_lbl, st_cor = status_labels_p.get(st, (st, "#334155"))
        dt_s = str(pd.get("data_pedido") or "")
        m_cod = dt_s[5:7] if len(dt_s) >= 7 else "12"
        if m_cod not in p_tot_val:
            m_cod = "12"
        val_p = float(pd.get("valor_total") or 0.0)
        cb_p = float(pd.get("cashback_gerado") or 0.0)
        q_p = int(pd.get("quantidade_total") or 0)
        if st not in matriz_p:
            matriz_p[st] = {
                "status": st,
                "label": st_lbl,
                "cor": st_cor,
                "valor": {mc: 0.0 for mc, _ in meses_meta},
                "cashback": {mc: 0.0 for mc, _ in meses_meta},
                "qtd": {mc: 0 for mc, _ in meses_meta},
                "total_valor": 0.0,
                "total_cashback": 0.0,
                "total_qtd": 0,
                "num_pedidos": 0,
            }
        matriz_p[st]["valor"][m_cod] = round(matriz_p[st]["valor"][m_cod] + val_p, 2)
        matriz_p[st]["cashback"][m_cod] = round(matriz_p[st]["cashback"][m_cod] + cb_p, 2)
        matriz_p[st]["qtd"][m_cod] += q_p
        matriz_p[st]["total_valor"] = round(matriz_p[st]["total_valor"] + val_p, 2)
        matriz_p[st]["total_cashback"] = round(matriz_p[st]["total_cashback"] + cb_p, 2)
        matriz_p[st]["total_qtd"] += q_p
        matriz_p[st]["num_pedidos"] += 1
        p_tot_val[m_cod] = round(p_tot_val[m_cod] + val_p, 2)
        p_tot_cb[m_cod] = round(p_tot_cb[m_cod] + cb_p, 2)
        p_tot_qtd[m_cod] += q_p
        p_meses_ativos.add(m_cod)

    pedidos_mes_a_mes = {
        "ano": datetime.now().year,
        "meses": meses_meta,
        "meses_ativos": sorted(list(p_meses_ativos)),
        "linhas": list(matriz_p.values()),
        "totais_valor": p_tot_val,
        "totais_cashback": p_tot_cb,
        "totais_qtd": p_tot_qtd,
        "total_valor_geral": round(sum(p_tot_val.values()), 2),
        "total_cashback_geral": round(sum(p_tot_cb.values()), 2),
        "total_qtd_geral": sum(p_tot_qtd.values()),
        "total_pedidos": len(pedidos_loja_all),
    }

    estoque_sku_ia, resumo_ia = calcular_estoque_preditivo_loja(conn, loja["id"])
    conn.close()
    return render_template(
        "portal_loja.html",
        loja=loja,
        todas_lojas=todas_lojas,
        produtos=produtos,
        carteiras_loja=carteiras_loja,
        total_cofre2_loja=total_cofre2_loja,
        pedidos_loja=pedidos_loja,
        vendas_loja=vendas_loja,
        ledger_loja=ledger_loja,
        extrato_mes_a_mes=extrato_mes_a_mes,
        vendas_mes_a_mes=vendas_mes_a_mes,
        pedidos_mes_a_mes=pedidos_mes_a_mes,
        tier_loja=tier_loja,
        niveis_tabela=NIVEIS_DISTRIBUIDOR,
        estoque_sku_ia=estoque_sku_ia,
        resumo_ia=resumo_ia,
    )


# ==============================================================================
# PERFIL 3: APP DO CONSUMIDOR FINAL (MOBILE-FIRST + CÂMERA EAN-13)
# ==============================================================================

@app.route("/app")
@login_required
def app_consumidor():
    conn = get_db()
    cf_id = request.args.get("cliente_id", type=int) or session.get("cliente_final_id") or 1
    consumidor = conn.execute("SELECT * FROM clientes_finais WHERE id = ?", (cf_id,)).fetchone()
    if not consumidor:
        consumidor = conn.execute("SELECT * FROM clientes_finais ORDER BY id LIMIT 1").fetchone()
    consumidor = dict(consumidor)

    todos_clientes = [dict(r) for r in conn.execute("SELECT id, nome FROM clientes_finais ORDER BY nome").fetchall()]
    lojas = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia, segmento, cidade_uf, estoque_virtual_sellout FROM distribuidores WHERE ativo = 1 ORDER BY nome_fantasia").fetchall()]
    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY nome").fetchall()]

    # Carteiras travadas por Loja (COFRE 2)
    carteiras = [dict(r) for r in conn.execute("""
        SELECT c.*, d.nome_fantasia, d.codigo_loja, d.segmento, d.cidade_uf, d.whatsapp as loja_whatsapp
        FROM carteiras_consumidor_loja c
        JOIN distribuidores d ON c.distribuidor_id = d.id
        WHERE c.cliente_final_id = ?
        ORDER BY c.saldo_disponivel DESC
    """, (consumidor["id"],)).fetchall()]
    saldo_total_carteiras = round(sum(float(x["saldo_disponivel"] or 0) for x in carteiras), 2)

    minhas_compras = [dict(r) for r in conn.execute("""
        SELECT v.*, d.nome_fantasia, d.codigo_loja
        FROM vendas_b2c v JOIN distribuidores d ON v.distribuidor_id = d.id
        WHERE v.cliente_final_id = ?
        ORDER BY v.id DESC LIMIT 15
    """, (consumidor["id"],)).fetchall()]

    conn.close()
    return render_template(
        "app_consumidor.html",
        consumidor=consumidor,
        todos_clientes=todos_clientes,
        lojas=lojas,
        produtos=produtos,
        carteiras=carteiras,
        saldo_total_carteiras=saldo_total_carteiras,
        minhas_compras=minhas_compras,
    )


# ==============================================================================
# APIs TRANSACIONAIS — DOIS COFRES & TRAVA ANTI-FRAUDE
# ==============================================================================

@app.route("/api/pedidos-b2b", methods=["POST"])
@login_required
def api_criar_pedido_b2b():
    f = request.form
    dist_id = int(f.get("distribuidor_id") or 0)
    qtd = int(float(f.get("quantidade_total") or 0))
    valor = round(_parse_float(f.get("valor_total"), 0.0), 2)
    itens = (f.get("itens_resumo") or "Mix Cosméticos Profissionais Lumina Pro").strip()
    obs = (f.get("observacoes") or "").strip()

    if dist_id <= 0 or qtd <= 0 or valor <= 0:
        flash("Informe distribuidor, quantidade (> 0) e valor total válido.", "danger")
        return redirect(request.referrer or url_for("pedidos_b2b_view"))

    conn = get_db()
    dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not dist:
        conn.close()
        flash("Distribuidor não encontrado.", "danger")
        return redirect(request.referrer or url_for("pedidos_b2b_view"))

    # REGRA DE OURO B2B + NÍVEL PROGRESSIVO: quantidade >= 50 E valor >= R$ 1.000,00 -> 5% a 7% conforme nível!
    tier_dist = calcular_nivel_distribuidor(conn, dist_id)
    pct_b2b = float(tier_dist["pct_b2b"])
    atingiu_meta = 1 if (qtd >= 50 and valor >= 1000.00) else 0
    cashback = round(valor * (pct_b2b / 100.0), 2) if atingiu_meta else 0.00

    seq = conn.execute("SELECT COUNT(*) FROM pedidos_b2b").fetchone()[0] + 101
    num_ped = f"PED-{datetime.now().year}-{seq:04d}"
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")
    operador = session.get("user_name", "Diretoria")

    if not obs:
        if atingiu_meta:
            obs = f"Meta atingida ({qtd} un. >= 50 e R$ {valor:,.2f} >= R$ 1.000): 5% creditado em cashback B2B."
        else:
            obs = f"Abaixo da meta ({qtd} un. / R$ {valor:,.2f}): Estoque Virtual abastecido (+{qtd} un.), sem cashback B2B."

    origem_ped = (f.get("origem_pedido") or ("PORTAL_DISTRIBUIDOR" if session.get("user_perfil") == "DISTRIBUIDOR" else "FABRICA_MASTER")).strip().upper()
    desc_pct_in = round(_parse_float(f.get("desconto_pct"), 0.0), 2)
    sku_ean_in = (f.get("produto_ean") or "").strip()
    ia_json = (f.get("ia_payload_json") or "").strip()

    # Se veio do Portal do Distribuidor ou Reposição IA -> nasce AGUARDANDO_APROVACAO na Central da Fábrica!
    eh_pendente = origem_ped in ("PORTAL_DISTRIBUIDOR", "IA_REPOSICAO")
    status_inicial = "AGUARDANDO_APROVACAO" if eh_pendente else "FATURADO"

    payload_para_salvar = ia_json
    if not payload_para_salvar and sku_ean_in:
        pr_tmp = conn.execute("SELECT * FROM produtos WHERE ean13 = ?", (sku_ean_in,)).fetchone()
        if pr_tmp:
            payload_para_salvar = json.dumps([{"ean": pr_tmp["ean13"], "sku": pr_tmp["sku"], "nome": pr_tmp["nome"], "qtd": qtd, "preco": float(pr_tmp["preco_atacado"])}])

    cur_ped = conn.execute("""
        INSERT INTO pedidos_b2b (
            numero_pedido, distribuidor_id, data_pedido, quantidade_total, valor_total,
            atingiu_meta_cashback, percentual_cashback, cashback_gerado, itens_resumo, observacoes,
            criado_por, status_pedido, origem_pedido, desconto_pct, payload_itens_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (num_ped, dist_id, agora, qtd, valor, atingiu_meta, pct_b2b, cashback, itens, obs, operador, status_inicial, origem_ped, desc_pct_in, payload_para_salvar))
    pedido_novo_id = cur_ped.lastrowid

    if eh_pendente:
        _registrar_webhook(
            conn, "Diretoria Fábrica Lumina Pro", dist["whatsapp"], "NOVO_PEDIDO_B2B_RECEBIDO",
            f"Novo pedido {num_ped} recebido de {dist['nome_fantasia']} ({qtd} un. | R$ {valor:,.2f}) aguardando aprovação na Central de Pedidos Recebidos."
        )
        conn.commit()
        conn.close()
        flash(f"Pedido {num_ped} ({qtd} un. · R$ {valor:,.2f}) enviado com sucesso para a Fábrica! Assim que aprovado na Central da Fábrica, seu Estoque Virtual e Cashback ({pct_b2b:.1f}%) serão liberados.", "success")
        return redirect(request.referrer or url_for("portal_loja", dist_id=dist_id))

    # Se lançado direto pela Fábrica (Master) -> fatura e credita na hora!
    _efetivar_faturamento_pedido_b2b(conn, pedido_novo_id, operador)
    if atingiu_meta and cashback > 0:
        flash(f"Pedido {num_ped} faturado! META ATINGIDA (Nível {tier_dist['nome']} · {pct_b2b:.1f}%): +R$ {cashback:,.2f} creditado para {dist['nome_fantasia']} e +{qtd} un. no Estoque Virtual.", "success")
    else:
        flash(f"Pedido {num_ped} faturado! Estoque Virtual abastecido (+{qtd} un.), porém abaixo da meta de 50 un. + R$ 1.000,00 (sem cashback B2B).", "warning")

    conn.commit()
    conn.close()
    return redirect(request.referrer or url_for("pedidos_b2b_view"))


def _efetivar_faturamento_pedido_b2b(conn, pedido_id, operador):
    """Efetiva um pedido B2B: grava itens por SKU, soma Estoque Virtual, credita Cashback e registra Ledger/WhatsApp."""
    ped = conn.execute("SELECT * FROM pedidos_b2b WHERE id = ?", (pedido_id,)).fetchone()
    if not ped:
        return
    dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (ped["distribuidor_id"],)).fetchone()
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 1. Grava itens SKU em pedidos_b2b_itens (se houver payload JSON e ainda não gravados)
    ja_itens = conn.execute("SELECT COUNT(*) FROM pedidos_b2b_itens WHERE pedido_id = ?", (pedido_id,)).fetchone()[0]
    if ja_itens == 0 and ped["payload_itens_json"]:
        try:
            ia_list = json.loads(ped["payload_itens_json"])
            desc_p = float(ped["desconto_pct"] or 0.0)
            for it in ia_list:
                q_i = int(it.get("qtd") or 0)
                if q_i <= 0:
                    continue
                pu = float(it.get("preco") or 30.0)
                vb = round(q_i * pu, 2)
                dv = round(vb * (desc_p / 100.0), 2)
                conn.execute("""
                    INSERT INTO pedidos_b2b_itens (
                        pedido_id, distribuidor_id, data_pedido, sku, produto_ean, produto_nome,
                        quantidade, valor_unitario, valor_bruto, desconto_pct, desconto_valor, valor_liquido
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (pedido_id, ped["distribuidor_id"], ped["data_pedido"], it["sku"], it["ean"], it["nome"], q_i, pu, vb, desc_p, dv, round(vb - dv, 2)))
        except Exception:
            pass

    # 2. Abastece Estoque Virtual + Credita Cashback B2B
    qtd = int(ped["quantidade_total"] or 0)
    cb = float(ped["cashback_gerado"] or 0.0) if ped["atingiu_meta_cashback"] else 0.0
    conn.execute("""
        UPDATE distribuidores
        SET estoque_virtual_sellout = estoque_virtual_sellout + ?,
            saldo_b2b_master = saldo_b2b_master + ?
        WHERE id = ?
    """, (qtd, cb, ped["distribuidor_id"]))

    # 3. Registra no Wallet Ledger + WhatsApp
    if cb > 0:
        conn.execute("""
            INSERT INTO wallet_ledger (
                data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
                loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
            ) VALUES (?, 'COFRE_1_MASTER_LOJA', 'CREDITO_B2B_5PCT', 'DISTRIBUIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, ?)
        """, (
            agora, dist["id"], dist["nome_fantasia"], dist["codigo_loja"], cb, ped["numero_pedido"],
            f"Cashback Atacado {ped['percentual_cashback']:.1f}% sobre {ped['numero_pedido']} ({qtd} un. / R$ {ped['valor_total']:,.2f})", operador
        ))
        _registrar_webhook(
            conn, dist["nome_fantasia"], dist["whatsapp"], "PEDIDO_B2B_APROVADO",
            f"Pedido {ped['numero_pedido']} APROVADO e FATURADO pela Fábrica! +{qtd} un. no Estoque Virtual e +R$ {cb:,.2f} ({ped['percentual_cashback']:.1f}%) creditado no seu saldo!"
        )
    else:
        _registrar_webhook(
            conn, dist["nome_fantasia"], dist["whatsapp"], "PEDIDO_B2B_APROVADO",
            f"Pedido {ped['numero_pedido']} APROVADO e FATURADO pela Fábrica! +{qtd} un. adicionadas ao seu Estoque Virtual."
        )


@app.route("/master/pedidos-recebidos")
@master_required
def pedidos_recebidos_view():
    """Central de Pedidos Recebidos pela Fábrica vindos de todos os Distribuidores."""
    status_f = (request.args.get("status") or "TODOS").strip().upper()
    dist_f = request.args.get("dist_id", type=int)

    conn = get_db()
    distribuidores = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia FROM distribuidores ORDER BY nome_fantasia").fetchall()]
    all_peds = [dict(r) for r in conn.execute("""
        SELECT p.*, d.nome_fantasia, d.codigo_loja, d.whatsapp, d.cidade_uf, d.responsavel
        FROM pedidos_b2b p
        JOIN distribuidores d ON p.distribuidor_id = d.id
        ORDER BY (CASE WHEN p.status_pedido = 'AGUARDANDO_APROVACAO' THEN 0 ELSE 1 END), p.id DESC
    """).fetchall()]

    for p in all_peds:
        p["tier"] = calcular_nivel_distribuidor(conn, p["distribuidor_id"])
        p["valor_bruto_calc"] = float(p.get("valor_bruto") or p.get("valor_total") or 0.0)
        itens_p = []
        if p.get("payload_itens_json"):
            try:
                itens_p = json.loads(p["payload_itens_json"])
            except Exception:
                itens_p = []
        if not itens_p:
            itens_db = conn.execute("SELECT sku, produto_ean as ean, produto_nome as nome, quantidade as qtd, valor_unitario as preco FROM pedidos_b2b_itens WHERE pedido_id = ?", (p["id"],)).fetchall()
            itens_p = [dict(x) for x in itens_db]
        p["itens_lista"] = itens_p
        p["itens_lista_json"] = json.dumps(itens_p, ensure_ascii=False)

    kpis_rec = {
        "aguardando_cnt": sum(1 for p in all_peds if p["status_pedido"] == "AGUARDANDO_APROVACAO"),
        "aguardando_val": round(sum(float(p["valor_total"] or 0) for p in all_peds if p["status_pedido"] == "AGUARDANDO_APROVACAO"), 2),
        "faturados_cnt": sum(1 for p in all_peds if p["status_pedido"] == "FATURADO"),
        "faturados_val": round(sum(float(p["valor_total"] or 0) for p in all_peds if p["status_pedido"] == "FATURADO"), 2),
        "transporte_cnt": sum(1 for p in all_peds if p["status_pedido"] in ("EM_TRANSPORTE", "ENTREGUE")),
        "total_cnt": len(all_peds),
        "total_val": round(sum(float(p["valor_total"] or 0) for p in all_peds if p["status_pedido"] != "RECUSADO"), 2),
    }

    pedidos_filtrados = all_peds
    if status_f != "TODOS":
        pedidos_filtrados = [p for p in pedidos_filtrados if p["status_pedido"] == status_f]
    if dist_f:
        pedidos_filtrados = [p for p in pedidos_filtrados if p["distribuidor_id"] == dist_f]

    conn.close()
    return render_template(
        "pedidos_recebidos.html",
        pedidos=pedidos_filtrados,
        kpis_rec=kpis_rec,
        distribuidores=distribuidores,
        status_atual=status_f,
        dist_atual=dist_f or 0,
    )


@app.route("/api/pedidos-b2b/<int:ped_id>/status", methods=["POST"])
@master_required
def api_status_pedido_b2b(ped_id):
    acao = (request.form.get("acao") or "").strip().upper()
    operador = session.get("user_name", "Diretoria Fábrica")
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")

    conn = get_db()
    ped = conn.execute("SELECT * FROM pedidos_b2b WHERE id = ?", (ped_id,)).fetchone()
    if not ped:
        conn.close()
        flash("Pedido não encontrado.", "danger")
        return redirect(url_for("pedidos_recebidos_view"))

    if acao == "APROVAR" and ped["status_pedido"] == "AGUARDANDO_APROVACAO":
        desc_pct_aprov = max(0.0, min(50.0, round(_parse_float(request.form.get("desconto_pct"), float(ped["desconto_pct"] or 0.0)), 2)))
        parecer_aprov = (request.form.get("parecer_aprovador") or "").strip()

        val_bruto = float(ped["valor_bruto"] or ped["valor_total"] or 0.0)
        desc_val = round(val_bruto * (desc_pct_aprov / 100.0), 2)
        val_liq = round(max(0.0, val_bruto - desc_val), 2)

        tier_d = calcular_nivel_distribuidor(conn, ped["distribuidor_id"])
        pct_cb = float(tier_d["pct_b2b"])
        qtd_p = int(ped["quantidade_total"] or 0)
        atingiu = 1 if (qtd_p >= 50 and val_liq >= 1000.00) else 0
        novo_cb = round(val_liq * (pct_cb / 100.0), 2) if atingiu else 0.00

        conn.execute("""
            UPDATE pedidos_b2b
            SET status_pedido = 'FATURADO',
                valor_bruto = ?,
                desconto_pct = ?,
                desconto_valor = ?,
                valor_total = ?,
                atingiu_meta_cashback = ?,
                percentual_cashback = ?,
                cashback_gerado = ?,
                parecer_aprovador = ?,
                aprovado_por = ?,
                data_atualizacao = ?
            WHERE id = ?
        """, (val_bruto, desc_pct_aprov, desc_val, val_liq, atingiu, pct_cb, novo_cb, parecer_aprov, operador, agora, ped_id))
        _efetivar_faturamento_pedido_b2b(conn, ped_id, operador)
        flash(
            f"Pedido {ped['numero_pedido']} APROVADO e FATURADO por {operador}! "
            f"Desconto: {desc_pct_aprov:.1f}% (-R$ {desc_val:,.2f}) · Valor Líquido: R$ {val_liq:,.2f} · Cashback B2B: +R$ {novo_cb:,.2f}.",
            "success"
        )
    elif acao == "DESPACHAR":
        conn.execute("UPDATE pedidos_b2b SET status_pedido = 'EM_TRANSPORTE', data_atualizacao = ? WHERE id = ?", (agora, ped_id))
        flash(f"Pedido {ped['numero_pedido']} marcado como EM TRANSPORTE!", "success")
    elif acao == "ENTREGAR":
        conn.execute("UPDATE pedidos_b2b SET status_pedido = 'ENTREGUE', data_atualizacao = ? WHERE id = ?", (agora, ped_id))
        flash(f"Pedido {ped['numero_pedido']} marcado como ENTREGUE!", "success")
    elif acao == "COMENTAR" and ped["status_pedido"] == "AGUARDANDO_APROVACAO":
        parecer_com = (request.form.get("parecer_aprovador") or "").strip()
        if not parecer_com:
            flash("Digite um comentário/parecer antes de enviar ao distribuidor.", "warning")
        else:
            conn.execute(
                "UPDATE pedidos_b2b SET parecer_aprovador = ?, aprovado_por = ?, data_atualizacao = ? WHERE id = ?",
                (parecer_com, operador, agora, ped_id)
            )
            dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (ped["distribuidor_id"],)).fetchone()
            if dist:
                _registrar_webhook(
                    conn, dist["nome_fantasia"], dist["whatsapp"], "COMENTARIO_APROVACAO_PEDIDO",
                    f"Comentário do Comercial sobre o pedido {ped['numero_pedido']} ({ped['forma_pagamento']} · {ped['prazo_pagamento']}): {parecer_com}"
                )
            flash(f"Comentário enviado ao distribuidor sobre o pedido {ped['numero_pedido']}! Status mantido em Aguardando Aprovação.", "success")
    elif acao == "RECUSAR" and ped["status_pedido"] == "AGUARDANDO_APROVACAO":
        parecer_rec = (request.form.get("parecer_aprovador") or "").strip() or "Pedido recusado pela gerência comercial."
        conn.execute(
            "UPDATE pedidos_b2b SET status_pedido = 'RECUSADO', parecer_aprovador = ?, aprovado_por = ?, data_atualizacao = ? WHERE id = ?",
            (parecer_rec, operador, agora, ped_id)
        )
        dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (ped["distribuidor_id"],)).fetchone()
        if dist:
            _registrar_webhook(
                conn, dist["nome_fantasia"], dist["whatsapp"], "PEDIDO_B2B_RECUSADO",
                f"Pedido {ped['numero_pedido']} ({ped['forma_pagamento']} · {ped['prazo_pagamento']}) RECUSADO pela Fábrica. Parecer: {parecer_rec}"
            )
        flash(f"Pedido {ped['numero_pedido']} RECUSADO com parecer registrado para o distribuidor.", "warning")

    conn.commit()
    conn.close()
    return redirect(request.referrer or url_for("pedidos_recebidos_view"))


@app.route("/api/liquidar", methods=["POST"])
@master_required
def api_liquidar_cofre1():
    f = request.form
    dist_id = int(f.get("distribuidor_id") or 0)
    forma = (f.get("forma_pagamento") or "PIX").strip().upper()
    if forma not in ("PIX", "DINHEIRO"):
        forma = "PIX"
    valor_req = round(_parse_float(f.get("valor_liquidar"), 0.0), 2)
    obs = (f.get("observacoes") or "").strip()

    conn = get_db()
    dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not dist:
        conn.close()
        flash("Distribuidor não encontrado.", "danger")
        return redirect(request.referrer or url_for("dashboard_master"))

    s_b2b = float(dist["saldo_b2b_master"] or 0.0)
    s_sell = float(dist["saldo_sellout_master"] or 0.0)
    saldo_disp = round(s_b2b + s_sell, 2)

    if valor_req <= 0:
        valor_req = saldo_disp
    if saldo_disp <= 0 or valor_req > saldo_disp + 0.01:
        conn.close()
        flash(f"Valor inválido! Saldo disponível para {dist['nome_fantasia']}: R$ {saldo_disp:,.2f}.", "danger")
        return redirect(request.referrer or url_for("dashboard_master"))

    # Abate primeiro de B2B, depois de Sell-Out
    abate_b2b = min(s_b2b, valor_req)
    abate_sell = round(valor_req - abate_b2b, 2)
    novo_b2b = round(max(0.0, s_b2b - abate_b2b), 2)
    novo_sell = round(max(0.0, s_sell - abate_sell), 2)

    cod_rand = random.randint(100000, 999999) if forma == "PIX" else random.randint(1000, 9999)
    comp = f"PIX-{cod_rand}" if forma == "PIX" else f"REC-DIN-{cod_rand}"
    tipo_ev = "LIQUIDACAO_PIX" if forma == "PIX" else "LIQUIDACAO_DINHEIRO"
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")
    operador = session.get("user_name", "Diretoria")

    conn.execute("""
        UPDATE distribuidores
        SET saldo_b2b_master = ?, saldo_sellout_master = ?, total_pago_master = total_pago_master + ?
        WHERE id = ?
    """, (novo_b2b, novo_sell, valor_req, dist_id))

    desc = f"Liquidação B2B via {forma} (Chave: {dist['chave_pix']})" if forma == "PIX" else "Liquidação B2B em Dinheiro Vivo com recibo assinado"
    if obs:
        desc += f" — {obs}"

    conn.execute("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, 'COFRE_1_MASTER_LOJA', ?, 'DISTRIBUIDOR', ?, ?, ?, ?, ?, ?, ?, ?)
    """, (agora, tipo_ev, dist_id, dist["nome_fantasia"], dist["codigo_loja"], -valor_req, forma, comp, desc, operador))

    _registrar_webhook(
        conn, dist["nome_fantasia"], dist["whatsapp"], f"LIQUIDACAO_{forma}_PAGA",
        f"Pagamento confirmado via {forma}! Liquidamos R$ {valor_req:,.2f} do seu Cashback Lumina Pro. Comprovante: {comp}."
    )

    conn.commit()
    conn.close()
    flash(f"Liquidação via {forma} concluída! R$ {valor_req:,.2f} pago a {dist['nome_fantasia']} — Comprovante imutável: {comp}.", "success")
    return redirect(request.referrer or url_for("dashboard_master"))


@app.route("/api/validar-sellout", methods=["POST"])
@login_required
def api_validar_sellout():
    """
    Motor Central de Sell-Out B2C (Câmera EAN-13 ou Foto da Embalagem):
    - Exige codigo_loja + produto_ean + cliente_final_id
    - Trava Anti-Fraude: bloqueia se estoque_virtual_sellout <= 0
    - Deduz 1 unidade do Estoque Virtual
    - Credita COFRE 1B (Bônus de Giro Fábrica -> Loja)
    - Credita COFRE 2 (Cashback Fidelidade Loja -> Consumidor, TRAVADO NAQUELA LOJA)
    """
    is_json = request.is_json or request.headers.get("X-Requested-With") == "fetch"
    data = request.get_json(silent=True) if request.is_json else request.form

    codigo_loja = (data.get("codigo_loja") or "").strip().upper()
    ean = (data.get("produto_ean") or "").strip()
    cf_id = int(data.get("cliente_final_id") or session.get("cliente_final_id") or 1)
    metodo = (data.get("metodo_captura") or "CAMERA_EAN13").strip().upper()

    evidencia_nome = None
    if not request.is_json and "evidencia_foto" in request.files:
        arq = request.files["evidencia_foto"]
        if arq and arq.filename:
            safe_fn = secure_filename(arq.filename)
            evidencia_nome = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_fn}"
            arq.save(os.path.join(UPLOAD_DIR, evidencia_nome))
            if metodo == "CAMERA_EAN13":
                metodo = "FOTO_UPLOAD"

    conn = get_db()
    loja = conn.execute("SELECT * FROM distribuidores WHERE upper(codigo_loja) = ? AND ativo = 1", (codigo_loja,)).fetchone()
    if not loja:
        conn.close()
        msg = f"Código de loja '{codigo_loja}' não encontrado ou inativo."
        return (jsonify({"ok": False, "erro": msg}), 400) if is_json else (flash(msg, "danger") or redirect(url_for("app_consumidor")))

    prod = conn.execute("SELECT * FROM produtos WHERE ean13 = ? AND ativo = 1", (ean,)).fetchone()
    if not prod:
        conn.close()
        msg = f"Código de barras EAN-13 '{ean}' não pertence ao catálogo oficial Lumina Pro."
        return (jsonify({"ok": False, "erro": msg}), 400) if is_json else (flash(msg, "danger") or redirect(url_for("app_consumidor")))

    consumidor = conn.execute("SELECT * FROM clientes_finais WHERE id = ?", (cf_id,)).fetchone()
    if not consumidor:
        conn.close()
        msg = "Consumidor não identificado."
        return (jsonify({"ok": False, "erro": msg}), 400) if is_json else (flash(msg, "danger") or redirect(url_for("app_consumidor")))

    # TRAVA ANTI-FRAUDE DE ESTOQUE VIRTUAL
    if int(loja["estoque_virtual_sellout"] or 0) <= 0:
        conn.close()
        msg = (
            f"BLOQUEIO ANTI-FRAUDE: A loja {loja['nome_fantasia']} ({loja['codigo_loja']}) está com Estoque Virtual ZERADO (0 un.). "
            f"A loja precisa fazer uma nova compra B2B na Fábrica antes de liberar novos cashbacks sell-out!"
        )
        return (jsonify({"ok": False, "bloqueio_antifraude": True, "erro": msg}), 400) if is_json else (flash(msg, "danger") or redirect(url_for("app_consumidor")))

    tier_loja_now = calcular_nivel_distribuidor(conn, loja["id"])
    mult_tier = float(tier_loja_now["mult_sellout"])
    bonus_master = round(float(prod["bonus_sellout_master"]) * mult_tier, 2)
    cb_consumidor = round(float(prod["cashback_consumidor_loja"]), 2)
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")
    seq = conn.execute("SELECT COUNT(*) FROM vendas_b2c").fetchone()[0] + 1
    protocolo = f"SELL-{datetime.now().year}-{seq:04d}"

    # 1. Baixa 1 unidade do Estoque Virtual + Credita Cofre 1B (Fábrica -> Loja)
    conn.execute("""
        UPDATE distribuidores
        SET estoque_virtual_sellout = estoque_virtual_sellout - 1,
            saldo_sellout_master = saldo_sellout_master + ?
        WHERE id = ?
    """, (bonus_master, loja["id"]))

    # 2. Credita Cofre 2 (Loja -> Consumidor, TRAVADO NAQUELA LOJA)
    carteira = conn.execute(
        "SELECT id, saldo_disponivel FROM carteiras_consumidor_loja WHERE cliente_final_id = ? AND distribuidor_id = ?",
        (consumidor["id"], loja["id"])
    ).fetchone()
    if carteira:
        novo_saldo_c2 = round(float(carteira["saldo_disponivel"] or 0) + cb_consumidor, 2)
        conn.execute("""
            UPDATE carteiras_consumidor_loja
            SET saldo_disponivel = saldo_disponivel + ?,
                total_acumulado = total_acumulado + ?,
                ultima_movimentacao = ?
            WHERE id = ?
        """, (cb_consumidor, cb_consumidor, agora, carteira["id"]))
    else:
        novo_saldo_c2 = cb_consumidor
        conn.execute("""
            INSERT INTO carteiras_consumidor_loja (
                cliente_final_id, distribuidor_id, saldo_disponivel, total_acumulado, total_resgatado, ultima_movimentacao
            ) VALUES (?, ?, ?, ?, 0.00, ?)
        """, (consumidor["id"], loja["id"], cb_consumidor, cb_consumidor, agora))

    # 3. Registra amarração de sell-out em vendas_b2c
    val_venda = round(float(prod["preco_sugerido_b2c"] or 79.90), 2)
    conn.execute("""
        INSERT INTO vendas_b2c (
            protocolo, data_hora, distribuidor_id, cliente_final_id, produto_ean,
            produto_nome, quantidade, valor_venda, metodo_captura, evidencia_arquivo,
            bonus_master_loja, cashback_loja_consumidor, status
        ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 'VALIDADO')
    """, (protocolo, agora, loja["id"], consumidor["id"], prod["ean13"], prod["nome"], val_venda, metodo, evidencia_nome, bonus_master, cb_consumidor))

    # 4. Registra os DOIS COFRES SEPARADAMENTE no Wallet Ledger imutável
    conn.execute("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, 'COFRE_1_MASTER_LOJA', 'CREDITO_SELLOUT', 'DISTRIBUIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, 'Motor Anti-Fraude')
    """, (
        agora, loja["id"], loja["nome_fantasia"], loja["codigo_loja"], bonus_master, protocolo,
        f"Bônus Giro Sell-Out EAN {prod['ean13']} ({prod['nome']}) — Estoque Virtual -1 un."
    ))

    conn.execute("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, 'COFRE_2_LOJA_CONSUMIDOR', 'CREDITO_B2C_LOJA', 'CONSUMIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, 'App Consumidor')
    """, (
        agora, consumidor["id"], consumidor["nome"], loja["codigo_loja"], cb_consumidor, protocolo,
        f"Cashback fidelidade travado na loja {loja['nome_fantasia']} ({prod['nome']})"
    ))

    # 5. Notificações WhatsApp / n8n (Consumidor + Loja)
    _registrar_webhook(
        conn, consumidor["nome"], consumidor["whatsapp"], "CASHBACK_B2C_CREDITADO",
        f"Parabéns {consumidor['nome'].split()[0]}! Você ganhou R$ {cb_consumidor:,.2f} de cashback na compra de {prod['nome']} na {loja['nome_fantasia']}. Seu saldo nessa loja agora é R$ {novo_saldo_c2:,.2f}!"
    )
    _registrar_webhook(
        conn, loja["nome_fantasia"], loja["whatsapp"], "BONUS_SELLOUT_CREDITADO",
        f"Venda B2C {protocolo} validada ({prod['nome']})! +R$ {bonus_master:,.2f} de Bônus Sell-Out creditado no seu saldo a receber da Fábrica."
    )

    novo_estq = int(loja["estoque_virtual_sellout"]) - 1
    conn.commit()
    conn.close()

    res_payload = {
        "ok": True,
        "protocolo": protocolo,
        "produto_nome": prod["nome"],
        "loja_nome": loja["nome_fantasia"],
        "codigo_loja": loja["codigo_loja"],
        "cashback_consumidor": cb_consumidor,
        "novo_saldo_loja_consumidor": novo_saldo_c2,
        "bonus_master_loja": bonus_master,
        "nivel_loja": tier_loja_now["nome"],
        "multiplicador_loja": mult_tier,
        "estoque_virtual_restante": novo_estq,
    }
    if is_json:
        return jsonify(res_payload)

    flash(
        f"Validado ({protocolo})! Você ganhou +R$ {cb_consumidor:,.2f} na carteira da {loja['nome_fantasia']} (Saldo: R$ {novo_saldo_c2:,.2f}).",
        "success"
    )
    return redirect(url_for("app_consumidor", cliente_id=cf_id))


@app.route("/api/resgatar-balcao", methods=["POST"])
@login_required
def api_resgatar_balcao():
    """Resgate do COFRE 2 no balcão da própria loja (desconto na próxima compra — ZERO saque na Fábrica)."""
    f = request.form
    carteira_id = int(f.get("carteira_id") or 0)
    valor_resg = round(_parse_float(f.get("valor_resgate"), 0.0), 2)

    conn = get_db()
    cart = conn.execute("""
        SELECT c.*, cf.nome as consumidor_nome, cf.whatsapp as consumidor_zap,
               d.nome_fantasia, d.codigo_loja
        FROM carteiras_consumidor_loja c
        JOIN clientes_finais cf ON c.cliente_final_id = cf.id
        JOIN distribuidores d ON c.distribuidor_id = d.id
        WHERE c.id = ?
    """, (carteira_id,)).fetchone()

    if not cart:
        conn.close()
        flash("Carteira não encontrada.", "danger")
        return redirect(request.referrer or url_for("portal_loja"))

    disp = round(float(cart["saldo_disponivel"] or 0.0), 2)
    if valor_resg <= 0:
        valor_resg = disp
    if disp <= 0 or valor_resg > disp + 0.01:
        conn.close()
        flash(f"Saldo insuficiente nessa loja! Disponível: R$ {disp:,.2f}.", "danger")
        return redirect(request.referrer or url_for("portal_loja"))

    agora = datetime.now().strftime("%Y-%m-%d %H:%M")
    voucher = f"VOUCH-{random.randint(1000, 9999)}"
    operador = session.get("user_name", "Balcão Loja")

    conn.execute("""
        UPDATE carteiras_consumidor_loja
        SET saldo_disponivel = ROUND(MAX(0, saldo_disponivel - ?), 2),
            total_resgatado = ROUND(total_resgatado + ?, 2),
            ultima_movimentacao = ?
        WHERE id = ?
    """, (valor_resg, valor_resg, agora, carteira_id))

    conn.execute("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, 'COFRE_2_LOJA_CONSUMIDOR', 'RESGATE_BALCAO', 'CONSUMIDOR', ?, ?, ?, ?, 'DESCONTO_BALCAO', ?, ?, ?)
    """, (
        agora, cart["cliente_final_id"], cart["consumidor_nome"], cart["codigo_loja"],
        -valor_resg, voucher,
        f"Desconto de R$ {valor_resg:,.2f} aplicado no balcão da {cart['nome_fantasia']}", operador
    ))

    _registrar_webhook(
        conn, cart["consumidor_nome"], cart["consumidor_zap"], "RESGATE_BALCAO_CONCLUIDO",
        f"Desconto aplicado! Você utilizou R$ {valor_resg:,.2f} do seu cashback na {cart['nome_fantasia']} (Voucher {voucher})."
    )

    conn.commit()
    conn.close()
    flash(f"Desconto de R$ {valor_resg:,.2f} aplicado no balcão para {cart['consumidor_nome']}! Voucher: {voucher}.", "success")
    return redirect(request.referrer or url_for("portal_loja"))


# ==============================================================================
# CADASTROS: PRODUTOS, DISTRIBUIDORES & EXPORTAÇÃO CSV
# ==============================================================================

@app.route("/api/produtos/novo", methods=["POST"])
@master_required
def api_novo_produto():
    f = request.form
    try:
        conn = get_db()
        conn.execute("""
            INSERT INTO produtos (
                ean13, sku, nome, linha, volume, preco_atacado, preco_sugerido_b2c,
                bonus_sellout_master, cashback_consumidor_loja, cor_tag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '#d97706')
        """, (
            (f.get("ean13") or "").strip(),
            (f.get("sku") or "").strip().upper(),
            (f.get("nome") or "").strip(),
            (f.get("linha") or "Linha Salão Pro").strip(),
            (f.get("volume") or "500ml").strip(),
            _parse_float(f.get("preco_atacado"), 30.0),
            _parse_float(f.get("preco_sugerido_b2c"), 79.90),
            _parse_float(f.get("bonus_sellout_master"), 6.0),
            _parse_float(f.get("cashback_consumidor_loja"), 4.5),
        ))
        conn.commit()
        conn.close()
        flash("Produto cosmético cadastrado com sucesso no catálogo EAN-13!", "success")
    except Exception as e:
        flash(f"Erro ao cadastrar produto: {e}", "danger")
    return redirect(url_for("catalogo_view"))


@app.route("/api/distribuidores/novo", methods=["POST"])
@master_required
def api_novo_distribuidor():
    f = request.form
    try:
        conn = get_db()
        cod = (f.get("codigo_loja") or "").strip().upper()
        conn.execute("""
            INSERT INTO distribuidores (
                codigo_loja, razao_social, nome_fantasia, cnpj, segmento, cidade_uf,
                responsavel, whatsapp, chave_pix, estoque_virtual_sellout
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """, (
            cod,
            (f.get("razao_social") or "").strip(),
            (f.get("nome_fantasia") or "").strip(),
            (f.get("cnpj") or "").strip(),
            (f.get("segmento") or "Barbearia").strip(),
            (f.get("cidade_uf") or "São Paulo - SP").strip(),
            (f.get("responsavel") or "").strip(),
            (f.get("whatsapp") or "").strip(),
            (f.get("chave_pix") or "").strip(),
        ))
        conn.commit()
        conn.close()
        flash(f"Distribuidor / Loja {cod} cadastrado com sucesso!", "success")
    except Exception as e:
        flash(f"Erro ao cadastrar distribuidor: {e}", "danger")
    return redirect(url_for("distribuidores_view"))


@app.route("/api/ledger/export")
@master_required
def api_export_ledger_csv():
    conn = get_db()
    rows = conn.execute("SELECT * FROM wallet_ledger ORDER BY id DESC").fetchall()
    conn.close()
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["ID", "DATA_HORA", "CANAL", "EVENTO", "ENTIDADE", "NOME", "LOJA_REF", "VALOR_RS", "FORMA_PGTO", "COMPROVANTE", "DESCRICAO", "OPERADOR"])
    for r in rows:
        writer.writerow([r["id"], r["data_hora"], r["cofre"], r["tipo_evento"], r["entidade_tipo"], r["entidade_nome"], r["loja_referencia"], f"{r['valor']:.2f}", r["forma_pagamento"], r["comprovante_ref"], r["descricao"], r["operador"]])
    return Response(
        out.getvalue().encode("utf-8-sig"),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=lumina_pro_wallet_ledger.csv"}
    )


@app.route("/analytics")
@login_required
def analytics_bi_view():
    """
    Painel BI Executivo com Cross-Filtering (estilo Power BI):
    - Ranking de Consumidores (Nome, Produto Principal, Qtde, Valor, Cashback Consumidor, Bônus Loja, Total)
    - Ranking de Produtos Mais Vendidos
    - Ranking Mês a Mês por Produto
    - Ranking Mês a Mês por Consumidor
    Ao clicar em qualquer linha de qualquer tabela, TODA a página filtra instantaneamente!
    """
    conn = get_db()
    rows = conn.execute("""
        SELECT
            v.id,
            v.protocolo,
            v.data_hora,
            substr(v.data_hora, 1, 7) AS mes_ano,
            v.distribuidor_id,
            d.codigo_loja,
            d.nome_fantasia AS loja_nome,
            v.cliente_final_id,
            cf.nome AS consumidor_nome,
            cf.cidade_uf AS consumidor_cidade,
            v.produto_ean,
            v.produto_nome,
            COALESCE(v.quantidade, 1) AS quantidade,
            COALESCE(v.valor_venda, p.preco_sugerido_b2c, 79.90) AS valor_venda,
            v.bonus_master_loja,
            v.cashback_loja_consumidor
        FROM vendas_b2c v
        JOIN distribuidores d ON v.distribuidor_id = d.id
        JOIN clientes_finais cf ON v.cliente_final_id = cf.id
        LEFT JOIN produtos p ON v.produto_ean = p.ean13
        ORDER BY v.data_hora DESC
    """).fetchall()

    dataset = []
    for r in rows:
        item = dict(r)
        item["total_bonificacao"] = round(float(item["bonus_master_loja"] or 0) + float(item["cashback_loja_consumidor"] or 0), 2)
        dataset.append(item)

    lojas = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia FROM distribuidores WHERE ativo = 1 ORDER BY nome_fantasia").fetchall()]
    loja_inicial = ""
    if session.get("user_perfil") == "DISTRIBUIDOR" and session.get("distribuidor_id"):
        lrow = next((l for l in lojas if l["id"] == session.get("distribuidor_id")), None)
        if lrow:
            loja_inicial = lrow["codigo_loja"]
    if request.args.get("loja"):
        loja_inicial = request.args.get("loja")

    conn.close()
    return render_template("analytics_bi.html", dataset=dataset, lojas=lojas, loja_inicial=loja_inicial)


@app.route("/master/ruptura-ia")
@login_required
def ruptura_ia_view():
    """
    Torre de Controle IA — Previsão de Ruptura de Estoque da Rede de Distribuidores:
    - Matriz Heatmap Distribuidor x SKU (cobertura em dias)
    - Impacto Financeiro (Receita em Risco nos próximos 15 dias)
    - Gráfico de Cobertura com Linha Vermelha Crítica (7 dias)
    - Disparo de Alerta Inteligente WhatsApp/n8n & Pedido Sugerido em 1 Clique
    """
    conn = get_db()
    loja_f = (request.args.get("loja") or "").strip().upper()
    risco_f = (request.args.get("risco") or "TODOS").strip().upper()

    distribuidores = [dict(r) for r in conn.execute("SELECT * FROM distribuidores WHERE ativo = 1 ORDER BY id ASC").fetchall()]
    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY sku ASC").fetchall()]

    matriz_lojas = []
    todos_skus = []
    tot_criticos = 0
    tot_atencao = 0
    tot_saudaveis = 0
    receita_risco_total = 0.0
    reposicao_un_total = 0
    reposicao_rs_total = 0.0
    coberturas_validas = []

    for d in distribuidores:
        skus_d, res_d = calcular_estoque_preditivo_loja(conn, d["id"])
        tier_d = calcular_nivel_distribuidor(conn, d["id"])
        by_sku = {s["sku"]: s for s in skus_d}
        rec_risco_loja = round(sum(float(s["receita_risco_15d"] or 0) for s in skus_d), 2)

        matriz_lojas.append({
            "loja": d,
            "tier": tier_d,
            "resumo": res_d,
            "by_sku": by_sku,
            "receita_risco": rec_risco_loja,
        })

        for s in skus_d:
            item = {
                "distribuidor_id": d["id"],
                "codigo_loja": d["codigo_loja"],
                "distribuidor_nome": d["nome_fantasia"],
                "responsavel": d["responsavel"],
                "whatsapp": d["whatsapp"],
                "tier_nome": tier_d["nome"],
                **s,
            }
            todos_skus.append(item)
            if s["risco"] in ("RUPTURA", "CRITICO"):
                tot_criticos += 1
            elif s["risco"] == "ATENCAO":
                tot_atencao += 1
            else:
                tot_saudaveis += 1
            receita_risco_total += float(s["receita_risco_15d"] or 0)
            if s["sugestao_ia"] > 0:
                reposicao_un_total += int(s["sugestao_ia"])
                reposicao_rs_total += float(s["sugestao_ia"]) * float(s["preco_atacado"])
            if s["dias_cobertura"] < 90:
                coberturas_validas.append(float(s["dias_cobertura"]))

    todos_skus.sort(key=lambda x: (x["dias_cobertura"], -x["receita_risco_15d"]))

    skus_filtrados = todos_skus
    if loja_f:
        skus_filtrados = [x for x in skus_filtrados if x["codigo_loja"] == loja_f]
    if risco_f == "CRITICOS":
        skus_filtrados = [x for x in skus_filtrados if x["risco"] in ("RUPTURA", "CRITICO")]
    elif risco_f == "ATENCAO":
        skus_filtrados = [x for x in skus_filtrados if x["risco"] == "ATENCAO"]
    elif risco_f == "SAUDAVEL":
        skus_filtrados = [x for x in skus_filtrados if x["risco"] == "SAUDAVEL"]

    top_urgentes = [x for x in todos_skus if x["dias_cobertura"] <= 30][:10]
    chart_ruptura = {
        "labels": [f"{x['codigo_loja']} · {x['sku']}" for x in top_urgentes],
        "dias": [round(float(x["dias_cobertura"]), 1) for x in top_urgentes],
        "cores": [
            "#dc2626" if x["risco"] in ("RUPTURA", "CRITICO") else ("#f59e0b" if x["risco"] == "ATENCAO" else "#10b981")
            for x in top_urgentes
        ],
    }

    kpis_rup = {
        "criticos": tot_criticos,
        "atencao": tot_atencao,
        "saudaveis": tot_saudaveis,
        "receita_risco_15d": round(receita_risco_total, 2),
        "cobertura_media": round(sum(coberturas_validas) / max(1, len(coberturas_validas)), 1),
        "reposicao_un": reposicao_un_total,
        "reposicao_rs": round(reposicao_rs_total, 2),
    }
    conn.close()
    return render_template(
        "ruptura_ia.html",
        kpis_rup=kpis_rup,
        matriz_lojas=matriz_lojas,
        produtos=produtos,
        distribuidores=distribuidores,
        skus_lista=skus_filtrados,
        chart_ruptura=chart_ruptura,
        loja_atual=loja_f,
        risco_atual=risco_f,
    )


@app.route("/api/ruptura/alertar-whatsapp", methods=["POST"])
@login_required
def api_ruptura_alertar_whatsapp():
    dist_id = int(request.form.get("distribuidor_id") or 0)
    conn = get_db()
    dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not dist:
        conn.close()
        flash("Distribuidor não encontrado.", "danger")
        return redirect(url_for("ruptura_ia_view"))

    skus, res = calcular_estoque_preditivo_loja(conn, dist_id)
    tier = calcular_nivel_distribuidor(conn, dist_id)
    crit_nomes = [f"{s['nome'].split()[0]} ({s['estoque_atual']} un. / {s['dias_cobertura']:.0f}d)" for s in skus if s["risco"] in ("RUPTURA", "CRITICO", "ATENCAO")][:3]
    resumo_txt = ", ".join(crit_nomes) if crit_nomes else "mix principal de giro rápido"
    msg = (
        f"Olá {dist['responsavel']}! Nossa IA Lumina Pro detectou risco de ruptura em {dist['nome_fantasia']}: "
        f"{resumo_txt}. Preparamos sua reposição sugerida de {res['sug_qtd_total']} un. com {tier['pct_b2b']:.1f}% de cashback (Nível {tier['nome']}). "
        f"Responda CONFIRMAR para faturarmos hoje e seus clientes não ficarem sem produto!"
    )
    _registrar_webhook(conn, dist["nome_fantasia"], dist["whatsapp"], "ALERTA_IA_RUPTURA_ESTOQUE", msg)
    conn.commit()
    conn.close()
    flash(f"Alerta IA enviado via WhatsApp/n8n para {dist['nome_fantasia']} ({dist['whatsapp']})! Mensagem registrada no log de auditoria.", "success")
    return redirect(request.referrer or url_for("ruptura_ia_view"))


CATALOGO_EXTRA_FABRICA = [
    {"ean13": "7898612340073", "sku": "LUM-BL-07", "nome": "Balm Modelador de Barba Wood & Amber 120ml", "linha": "Linha Barber", "volume": "120ml", "preco_atacado": 25.00, "preco_sugerido_b2c": 62.00},
    {"ean13": "7898612340080", "sku": "LUM-TN-08", "nome": "Tônico Fortalecedor Antiqueda Capilar 100ml", "linha": "Tratamento Pro", "volume": "100ml", "preco_atacado": 29.00, "preco_sugerido_b2c": 74.90},
    {"ean13": "7898612340097", "sku": "LUM-CD-09", "nome": "Condicionador Selante Keratin Gold 1L", "linha": "Linha Salão Pro", "volume": "1000ml", "preco_atacado": 32.00, "preco_sugerido_b2c": 84.90},
    {"ean13": "7898612340103", "sku": "LUM-LV-10", "nome": "Leave-in Protetor Solar & Térmico 200ml", "linha": "Finalização", "volume": "200ml", "preco_atacado": 27.00, "preco_sugerido_b2c": 69.90},
    {"ean13": "7898612340110", "sku": "LUM-ES-11", "nome": "Esfoliante Facial Detox Barber Club 150g", "linha": "Linha Barber", "volume": "150g", "preco_atacado": 23.00, "preco_sugerido_b2c": 58.00},
    {"ean13": "7898612340127", "sku": "LUM-KT-12", "nome": "Kit Home Care Pós-Progressiva (Shampoo + Máscara)", "linha": "Kit Home Care", "volume": "2x300ml", "preco_atacado": 54.00, "preco_sugerido_b2c": 139.90},
]


@app.route("/loja/fazer-pedido")
@login_required
def loja_fazer_pedido_view():
    """Tela dedicada do Distribuidor para montar pedido item a item (SKU, Qtde, Valor Unitário, Subtotal, Total)."""
    conn = get_db()
    dist_id = request.args.get("dist_id", type=int) or session.get("distribuidor_id") or 1
    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not loja:
        loja = conn.execute("SELECT * FROM distribuidores ORDER BY id LIMIT 1").fetchone()
    loja = dict(loja)
    todas_lojas = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia FROM distribuidores ORDER BY nome_fantasia").fetchall()]
    tier_loja = calcular_nivel_distribuidor(conn, loja["id"])
    estoque_sku_ia, resumo_ia = calcular_estoque_preditivo_loja(conn, loja["id"])
    sku_ia_map = {s["sku"]: s for s in estoque_sku_ia}

    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY linha, nome").fetchall()]
    for p in produtos:
        ia = sku_ia_map.get(p["sku"], {})
        p["estoque_atual"] = ia.get("estoque_atual", 0)
        p["dias_cobertura"] = ia.get("dias_cobertura", 30.0)
        p["risco"] = ia.get("risco", "SAUDAVEL")
        p["sugestao_ia"] = ia.get("sugestao_ia", 0)

    # Catálogo completo para busca livre por SKU (produtos da loja + linha extra da Fábrica fora de ruptura)
    skus_existentes = {p["sku"].upper() for p in produtos}
    catalogo_busca = [
        {
            "sku": p["sku"],
            "ean13": p["ean13"],
            "nome": p["nome"],
            "linha": p["linha"],
            "volume": p["volume"],
            "preco_atacado": float(p["preco_atacado"]),
            "preco_sugerido_b2c": float(p["preco_sugerido_b2c"]),
            "extra": False,
        }
        for p in produtos
    ]
    for ex in CATALOGO_EXTRA_FABRICA:
        if ex["sku"].upper() not in skus_existentes:
            catalogo_busca.append({**ex, "extra": True})

    conn.close()
    return render_template(
        "loja_fazer_pedido.html",
        loja=loja,
        todas_lojas=todas_lojas,
        tier_loja=tier_loja,
        produtos=produtos,
        catalogo_busca=catalogo_busca,
        catalogo_busca_json=json.dumps(catalogo_busca, ensure_ascii=False),
        catalogo_extra=CATALOGO_EXTRA_FABRICA,
        resumo_ia=resumo_ia,
    )


@app.route("/api/loja/enviar-pedido", methods=["POST"])
@login_required
def api_loja_enviar_pedido():
    """Recebe carrinho multi-SKU do Distribuidor, gera número oficial PED-YYYY-XXXX e envia para aprovação da Fábrica."""
    f = request.form
    dist_id = int(f.get("distribuidor_id") or session.get("distribuidor_id") or 1)
    itens_json_raw = (f.get("itens_pedido_json") or "[]").strip()
    obs = (f.get("observacoes") or "").strip()
    forma_pag = (f.get("forma_pagamento") or "Boleto").strip()
    prazo_pag = (f.get("prazo_pagamento") or "30 dias").strip()
    try:
        parcelas_pag = max(1, min(6, int(f.get("parcelas") or 1)))
    except Exception:
        parcelas_pag = 1
    if forma_pag not in ("Boleto", "Cartão", "PIX"):
        forma_pag = "Boleto"
    if prazo_pag not in ("À Vista", "30 dias", "45 dias", "90 dias"):
        prazo_pag = "30 dias"

    try:
        itens_req = json.loads(itens_json_raw)
    except Exception:
        itens_req = []

    conn = get_db()
    dist = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not dist:
        conn.close()
        flash("Distribuidor não encontrado.", "danger")
        return redirect(url_for("loja_fazer_pedido_view"))

    prods_by_ean = {r["ean13"]: dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1").fetchall()}
    prods_by_sku = {p["sku"].upper(): p for p in prods_by_ean.values()}
    for ex in CATALOGO_EXTRA_FABRICA:
        prods_by_ean.setdefault(ex["ean13"], ex)
        prods_by_sku.setdefault(ex["sku"].upper(), ex)

    itens_validos = []
    qtd_total = 0
    val_bruto_total = 0.0
    resumo_parts = []
    for it in itens_req:
        ean = str(it.get("ean") or "").strip()
        sku_in = str(it.get("sku") or "").strip().upper()
        q = int(it.get("qtd") or 0)
        pr = prods_by_ean.get(ean) or prods_by_sku.get(sku_in)
        if q <= 0 or not pr:
            continue
        ean = pr["ean13"]
        pu = float(pr["preco_atacado"])
        sub = round(q * pu, 2)
        qtd_total += q
        val_bruto_total = round(val_bruto_total + sub, 2)
        resumo_parts.append(f"{q}x {pr['sku']}")
        itens_validos.append({
            "ean": ean,
            "sku": pr["sku"],
            "nome": pr["nome"],
            "qtd": q,
            "preco": pu,
            "subtotal": sub,
        })

    if not itens_validos or qtd_total <= 0:
        conn.close()
        flash("Informe a quantidade de pelo menos 1 produto SKU para gerar o pedido.", "danger")
        return redirect(url_for("loja_fazer_pedido_view", dist_id=dist_id))

    tier_dist = calcular_nivel_distribuidor(conn, dist_id)
    pct_b2b = float(tier_dist["pct_b2b"])
    atingiu_meta = 1 if (qtd_total >= 50 and val_bruto_total >= 1000.00) else 0
    cb_prev = round(val_bruto_total * (pct_b2b / 100.0), 2) if atingiu_meta else 0.0

    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM pedidos_b2b").fetchone()[0]
    num_ped = f"PED-{datetime.now().year}-{max_id + 201:04d}"
    agora = datetime.now().strftime("%Y-%m-%d %H:%M")
    operador = session.get("user_name") or dist["responsavel"]
    itens_resumo = " + ".join(resumo_parts)

    conn.execute("""
        INSERT INTO pedidos_b2b (
            numero_pedido, distribuidor_id, data_pedido, quantidade_total, valor_total,
            valor_bruto, desconto_pct, desconto_valor, atingiu_meta_cashback, percentual_cashback,
            cashback_gerado, itens_resumo, observacoes, criado_por, status_pedido, origem_pedido,
            payload_itens_json, forma_pagamento, prazo_pagamento, parcelas
        ) VALUES (?, ?, ?, ?, ?, ?, 0.0, 0.0, ?, ?, ?, ?, ?, ?, 'AGUARDANDO_APROVACAO', 'PORTAL_DISTRIBUIDOR', ?, ?, ?, ?)
    """, (
        num_ped, dist_id, agora, qtd_total, val_bruto_total, val_bruto_total,
        atingiu_meta, pct_b2b, cb_prev, itens_resumo, obs or f"Pedido por SKU · {forma_pag} ({prazo_pag} · {parcelas_pag}x)",
        operador, json.dumps(itens_validos, ensure_ascii=False), forma_pag, prazo_pag, parcelas_pag
    ))

    _registrar_webhook(
        conn, "Aprovador Fábrica Lumina Pro", dist["whatsapp"], "NOVO_PEDIDO_B2B_RECEBIDO",
        f"Pedido {num_ped} enviado por {dist['nome_fantasia']} ({len(itens_validos)} SKUs | {qtd_total} un. | R$ {val_bruto_total:,.2f} | {forma_pag} · {prazo_pag} · {parcelas_pag}x) aguardando aprovação comercial."
    )
    conn.commit()
    conn.close()

    flash(
        f"Pedido {num_ped} gerado com sucesso ({qtd_total} un. · R$ {val_bruto_total:,.2f} · {forma_pag} / {prazo_pag} / {parcelas_pag}x) e enviado ao Gerente Comercial da Fábrica! Acompanhe o status abaixo.",
        "success"
    )
    return redirect(url_for("loja_meus_pedidos_view", dist_id=dist_id))


@app.route("/loja/meus-pedidos")
@login_required
def loja_meus_pedidos_view():
    """Guia dedicada do Distribuidor para acompanhar TODOS os seus pedidos por Status + Desconto Aprovado."""
    conn = get_db()
    dist_id = request.args.get("dist_id", type=int) or session.get("distribuidor_id") or 1
    status_f = (request.args.get("status") or "TODOS").strip().upper()

    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not loja:
        loja = conn.execute("SELECT * FROM distribuidores ORDER BY id LIMIT 1").fetchone()
    loja = dict(loja)
    todas_lojas = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia FROM distribuidores ORDER BY nome_fantasia").fetchall()]
    tier_loja = calcular_nivel_distribuidor(conn, loja["id"])

    all_peds = [dict(r) for r in conn.execute(
        "SELECT * FROM pedidos_b2b WHERE distribuidor_id = ? ORDER BY id DESC",
        (loja["id"],)
    ).fetchall()]

    for p in all_peds:
        p["valor_bruto_calc"] = float(p.get("valor_bruto") or p.get("valor_total") or 0.0)
        itens_p = []
        if p.get("payload_itens_json"):
            try:
                itens_p = json.loads(p["payload_itens_json"])
            except Exception:
                itens_p = []
        if not itens_p:
            itens_db = conn.execute("SELECT sku, produto_nome as nome, quantidade as qtd, valor_unitario as preco, valor_bruto as subtotal FROM pedidos_b2b_itens WHERE pedido_id = ?", (p["id"],)).fetchall()
            itens_p = [dict(x) for x in itens_db]
        p["itens_lista"] = itens_p

    counts = {
        "TODOS": len(all_peds),
        "AGUARDANDO_APROVACAO": sum(1 for p in all_peds if p["status_pedido"] == "AGUARDANDO_APROVACAO"),
        "FATURADO": sum(1 for p in all_peds if p["status_pedido"] == "FATURADO"),
        "EM_TRANSPORTE": sum(1 for p in all_peds if p["status_pedido"] == "EM_TRANSPORTE"),
        "ENTREGUE": sum(1 for p in all_peds if p["status_pedido"] == "ENTREGUE"),
        "RECUSADO": sum(1 for p in all_peds if p["status_pedido"] == "RECUSADO"),
    }

    peds_filtrados = all_peds if status_f == "TODOS" else [p for p in all_peds if p["status_pedido"] == status_f]
    tot_economizado_desc = round(sum(float(p.get("desconto_valor") or 0) for p in all_peds if p["status_pedido"] != "RECUSADO"), 2)
    tot_cashback_peds = round(sum(float(p.get("cashback_gerado") or 0) for p in all_peds if p["status_pedido"] not in ("RECUSADO", "AGUARDANDO_APROVACAO")), 2)

    conn.close()
    return render_template(
        "loja_meus_pedidos.html",
        loja=loja,
        todas_lojas=todas_lojas,
        tier_loja=tier_loja,
        pedidos=peds_filtrados,
        counts=counts,
        status_atual=status_f,
        tot_economizado_desc=tot_economizado_desc,
        tot_cashback_peds=tot_cashback_peds,
    )


@app.route("/loja/registrar-venda")
@login_required
def loja_registrar_venda_view():
    """
    PDV Rápido do Distribuidor (Registrar Venda / Baixa de Estoque):
    - Identifica produto oficial da Fábrica por SKU (ex: LUM-PM-04) OU Código de Barras EAN-13 (câmera/leitor USB/digitação)
    - Permite escolher Quantidade e Dia da Venda
    - Baixa o estoque real da loja na hora e dispara alerta IA se o SKU entrar em risco de ruptura!
    """
    conn = get_db()
    dist_id = request.args.get("dist_id", type=int) or session.get("distribuidor_id") or 1
    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ?", (dist_id,)).fetchone()
    if not loja:
        loja = conn.execute("SELECT * FROM distribuidores ORDER BY id LIMIT 1").fetchone()
    loja = dict(loja)

    todas_lojas = [dict(r) for r in conn.execute("SELECT id, codigo_loja, nome_fantasia FROM distribuidores ORDER BY nome_fantasia").fetchall()]
    tier_loja = calcular_nivel_distribuidor(conn, loja["id"])
    estoque_sku_ia, resumo_ia = calcular_estoque_preditivo_loja(conn, loja["id"])
    sku_map = {s["sku"]: s for s in estoque_sku_ia}

    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY nome").fetchall()]
    for p in produtos:
        ia = sku_map.get(p["sku"], {})
        p["estoque_atual"] = ia.get("estoque_atual", 0)
        p["dias_cobertura"] = ia.get("dias_cobertura", 30.0)
        p["risco"] = ia.get("risco", "SAUDAVEL")
        p["bonus_com_nivel"] = round(float(p["bonus_sellout_master"]) * float(tier_loja["mult_sellout"]), 2)

    clientes = [dict(r) for r in conn.execute("SELECT id, nome, whatsapp FROM clientes_finais ORDER BY nome").fetchall()]
    ultimas_vendas = [dict(r) for r in conn.execute("""
        SELECT v.*, cf.nome as consumidor_nome, p.sku
        FROM vendas_b2c v
        JOIN clientes_finais cf ON v.cliente_final_id = cf.id
        LEFT JOIN produtos p ON v.produto_ean = p.ean13
        WHERE v.distribuidor_id = ?
        ORDER BY v.id DESC LIMIT 15
    """, (loja["id"],)).fetchall()]

    hoje_str = datetime.now().strftime("%Y-%m-%d")
    alerta_pos_venda = session.pop("alerta_ruptura_pos_venda", None)
    conn.close()
    return render_template(
        "loja_registrar_venda.html",
        loja=loja,
        todas_lojas=todas_lojas,
        tier_loja=tier_loja,
        produtos=produtos,
        produtos_json=json.dumps(produtos, ensure_ascii=False),
        clientes=clientes,
        ultimas_vendas=ultimas_vendas,
        hoje_str=hoje_str,
        resumo_ia=resumo_ia,
        alerta_pos_venda=alerta_pos_venda,
    )


@app.route("/api/loja/registrar-venda", methods=["POST"])
@login_required
def api_loja_registrar_venda():
    """
    Processa venda lançada pelo Distribuidor no balcão:
    - Aceita SKU (ex: LUM-PM-04) OU Código de Barras EAN-13 (ex: 7898612340042)
    - Valida que é produto oficial da Fábrica
    - Valida estoque disponível (anti-fraude)
    - Baixa quantidade do estoque da loja, credita Bônus Sell-Out (com multiplicador do nível) e Cashback do Cliente
    - Recalcula IA de Ruptura na hora e gera alerta de reposição se o produto ficou crítico!
    """
    f = request.form
    dist_id = int(f.get("distribuidor_id") or session.get("distribuidor_id") or 1)
    codigo_prod = (f.get("codigo_produto") or "").strip().upper()
    qtd = max(1, int(float(f.get("quantidade") or 1)))
    data_venda = (f.get("data_venda") or datetime.now().strftime("%Y-%m-%d")).strip()
    cf_id_raw = (f.get("cliente_final_id") or "1").strip()
    novo_cli_nome = (f.get("novo_cliente_nome") or "").strip()
    novo_cli_zap = (f.get("novo_cliente_zap") or "").strip()

    conn = get_db()
    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ? AND ativo = 1", (dist_id,)).fetchone()
    if not loja:
        conn.close()
        flash("Distribuidor não encontrado.", "danger")
        return redirect(url_for("loja_registrar_venda_view"))

    # Identifica produto oficial da Fábrica por SKU OU por EAN-13!
    prod = conn.execute(
        "SELECT * FROM produtos WHERE (upper(sku) = ? OR ean13 = ?) AND ativo = 1",
        (codigo_prod, codigo_prod)
    ).fetchone()
    if not prod:
        conn.close()
        flash(f"Código '{codigo_prod}' NÃO encontrado no catálogo oficial Lumina Pro! Apenas produtos oficiais da Fábrica podem dar baixa e gerar cashback.", "danger")
        return redirect(url_for("loja_registrar_venda_view", dist_id=dist_id))

    # Verifica estoque virtual total da loja e do SKU
    estq_tot = int(loja["estoque_virtual_sellout"] or 0)
    if estq_tot < qtd:
        conn.close()
        flash(
            f"BLOQUEIO DE ESTOQUE: A loja {loja['nome_fantasia']} possui apenas {estq_tot} un. no Estoque Virtual (tentativa de baixar {qtd} un.). "
            f"Faça um novo pedido para a Fábrica primeiro!",
            "danger"
        )
        return redirect(url_for("loja_registrar_venda_view", dist_id=dist_id))

    # Identifica ou cria consumidor final rapidamente
    if cf_id_raw == "NOVO" and novo_cli_nome:
        cpf_fake = f"999.{random.randint(100,999)}.{random.randint(100,999)}-{random.randint(10,99)}"
        cur_cf = conn.execute(
            "INSERT INTO clientes_finais (nome, cpf, whatsapp, email, cidade_uf) VALUES (?, ?, ?, '', ?)",
            (novo_cli_nome, cpf_fake, novo_cli_zap or "(11) 90000-0000", loja["cidade_uf"])
        )
        cf_id = cur_cf.lastrowid
    else:
        cf_id = int(cf_id_raw or 1)

    consumidor = conn.execute("SELECT * FROM clientes_finais WHERE id = ?", (cf_id,)).fetchone()
    if not consumidor:
        consumidor = conn.execute("SELECT * FROM clientes_finais ORDER BY id LIMIT 1").fetchone()
        cf_id = consumidor["id"]

    # Calcula bônus com multiplicador do Nível Progressivo da Loja
    tier_now = calcular_nivel_distribuidor(conn, loja["id"])
    mult = float(tier_now["mult_sellout"])
    val_venda = round(float(prod["preco_sugerido_b2c"]) * qtd, 2)
    bonus_loja = round(float(prod["bonus_sellout_master"]) * mult * qtd, 2)
    cb_cliente = round(float(prod["cashback_consumidor_loja"]) * qtd, 2)

    hora_now = datetime.now().strftime("%H:%M")
    data_hora_reg = f"{data_venda} {hora_now}"
    max_v = conn.execute("SELECT COALESCE(MAX(id), 0) FROM vendas_b2c").fetchone()[0]
    protocolo = f"PDV-{datetime.now().year}-{max_v + 1:04d}"

    # 1. Registra a venda B2C (PDV da Loja)
    conn.execute("""
        INSERT INTO vendas_b2c (
            protocolo, data_hora, distribuidor_id, cliente_final_id, produto_ean,
            produto_nome, quantidade, valor_venda, metodo_captura, evidencia_arquivo,
            bonus_master_loja, cashback_loja_consumidor, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PDV_DISTRIBUIDOR', NULL, ?, ?, 'VALIDADO')
    """, (protocolo, data_hora_reg, loja["id"], cf_id, prod["ean13"], prod["nome"], qtd, val_venda, bonus_loja, cb_cliente))

    # 2. Baixa estoque virtual da loja + credita bônus sell-out
    conn.execute("""
        UPDATE distribuidores
        SET estoque_virtual_sellout = MAX(0, estoque_virtual_sellout - ?),
            saldo_sellout_master = ROUND(saldo_sellout_master + ?, 2)
        WHERE id = ?
    """, (qtd, bonus_loja, loja["id"]))

    # 3. Credita cashback na carteira do consumidor travada nesta loja
    cart = conn.execute(
        "SELECT id FROM carteiras_consumidor_loja WHERE cliente_final_id = ? AND distribuidor_id = ?",
        (cf_id, loja["id"])
    ).fetchone()
    if cart:
        conn.execute("""
            UPDATE carteiras_consumidor_loja
            SET saldo_disponivel = ROUND(saldo_disponivel + ?, 2),
                total_acumulado = ROUND(total_acumulado + ?, 2),
                ultima_movimentacao = ?
            WHERE id = ?
        """, (cb_cliente, cb_cliente, data_hora_reg, cart["id"]))
    else:
        conn.execute("""
            INSERT INTO carteiras_consumidor_loja (
                cliente_final_id, distribuidor_id, saldo_disponivel, total_acumulado, total_resgatado, ultima_movimentacao
            ) VALUES (?, ?, ?, ?, 0.00, ?)
        """, (cf_id, loja["id"], cb_cliente, cb_cliente, data_hora_reg))

    # 4. Registra no Wallet Ledger separado (Fábrica -> Loja e Loja -> Cliente)
    conn.execute("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, 'COFRE_1_MASTER_LOJA', 'CREDITO_SELLOUT', 'DISTRIBUIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, ?)
    """, (
        data_hora_reg, loja["id"], loja["nome_fantasia"], loja["codigo_loja"], bonus_loja, protocolo,
        f"Venda PDV Loja: {qtd}x {prod['sku']} ({prod['nome']}) · Nível {tier_now['nome']} ({mult:.2f}x)",
        session.get("user_name", loja["responsavel"])
    ))
    conn.execute("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, 'COFRE_2_LOJA_CONSUMIDOR', 'CREDITO_B2C_LOJA', 'CONSUMIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, ?)
    """, (
        data_hora_reg, cf_id, consumidor["nome"], loja["codigo_loja"], cb_cliente, protocolo,
        f"Cashback PDV travado na loja {loja['nome_fantasia']} ({qtd}x {prod['sku']})",
        session.get("user_name", loja["responsavel"])
    ))

    # 5. Recalcula IA de Ruptura imediatamente após a baixa de estoque!
    skus_pos, _ = calcular_estoque_preditivo_loja(conn, loja["id"])
    sku_info = next((s for s in skus_pos if s["sku"] == prod["sku"]), None)
    if sku_info and sku_info["risco"] in ("RUPTURA", "CRITICO", "ATENCAO"):
        session["alerta_ruptura_pos_venda"] = {
            "sku": sku_info["sku"],
            "nome": sku_info["nome"],
            "estoque_atual": sku_info["estoque_atual"],
            "dias_cobertura": sku_info["dias_cobertura"],
            "data_ruptura": sku_info["data_ruptura"],
            "risco": sku_info["risco"],
            "sugestao_ia": sku_info["sugestao_ia"],
        }

    conn.commit()
    conn.close()
    flash(
        f"Venda {protocolo} registrada ({qtd}x {prod['sku']} em {data_venda})! Estoque baixado (-{qtd} un.) · "
        f"+R$ {bonus_loja:,.2f} de bônus para sua loja ({tier_now['nome']} {mult:.2f}x) · +R$ {cb_cliente:,.2f} para {consumidor['nome'].split()[0]}.",
        "success"
    )
    return redirect(url_for("loja_registrar_venda_view", dist_id=dist_id))


def _norm_txt(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode("ascii")
    return s.lower().strip()


_PT_NUMS = {
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5,
    "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12,
    "quinze": 15, "vinte": 20, "trinta": 30, "duzia": 12,
}

_SKU_KEYWORDS = {
    "LUM-SH-01": ["shampoo", "xampu", "keratin", "queratina", "reconstrutor", "gold"],
    "LUM-MS-02": ["mascara", "argan", "ojon", "nutricao", "creme", "hidratacao"],
    "LUM-PR-03": ["progressiva", "organica", "liss", "silk", "alisamento"],
    "LUM-PM-04": ["pomada", "matte", "mate", "modeladora", "cera", "barber"],
    "LUM-OL-05": ["oleo", "barba", "cedro", "menta"],
    "LUM-FN-06": ["serum", "finalizador", "termoativado", "termico", "shine", "protetor"],
}


def _extrair_qtd_segmento(seg_norm):
    if "meia duzia" in seg_norm:
        return 6
    m = re.search(r"\b(\d{1,3})\b", seg_norm)
    if m:
        v = int(m.group(1))
        if 1 <= v <= 200:
            return v
    for palavra, val in _PT_NUMS.items():
        if re.search(rf"\b{palavra}\b", seg_norm):
            return val
    return 1


@app.route("/api/loja/venda-ia-parse", methods=["POST"])
@login_required
def api_loja_venda_ia_parse():
    """
    Motor NLP (Voz / Áudio WhatsApp IA):
    Interpreta linguagem natural em português, identifica múltiplos produtos oficiais
    (por nome, apelido, SKU ou EAN-13), extrai quantidades, dia da venda e consumidor,
    e simula o impacto imediato no estoque e na previsão de ruptura IA.
    """
    data = request.get_json(silent=True) or {}
    dist_id = int(data.get("distribuidor_id") or session.get("distribuidor_id") or 1)
    texto_raw = (data.get("texto") or "").strip()
    if not texto_raw:
        return jsonify({"ok": False, "erro": "Fale ou digite a venda realizada para a IA interpretar."}), 400

    conn = get_db()
    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ? AND ativo = 1", (dist_id,)).fetchone()
    if not loja:
        conn.close()
        return jsonify({"ok": False, "erro": "Distribuidor não encontrado."}), 404
    loja = dict(loja)

    tier_now = calcular_nivel_distribuidor(conn, loja["id"])
    mult = float(tier_now["mult_sellout"])
    skus_ia, _ = calcular_estoque_preditivo_loja(conn, loja["id"])
    ia_map = {s["sku"]: s for s in skus_ia}

    produtos = [dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1 ORDER BY id").fetchall()]
    clientes = [dict(r) for r in conn.execute("SELECT id, nome, whatsapp FROM clientes_finais ORDER BY id").fetchall()]
    conn.close()

    txt_norm = _norm_txt(texto_raw)

    # 1. Data da venda por linguagem natural
    hoje = datetime.now()
    data_venda = hoje.strftime("%Y-%m-%d")
    data_label = f"Hoje ({hoje.strftime('%d/%m/%Y')})"
    if "anteontem" in txt_norm:
        dt = hoje - timedelta(days=2)
        data_venda = dt.strftime("%Y-%m-%d")
        data_label = f"Anteontem ({dt.strftime('%d/%m/%Y')})"
    elif "ontem" in txt_norm:
        dt = hoje - timedelta(days=1)
        data_venda = dt.strftime("%Y-%m-%d")
        data_label = f"Ontem ({dt.strftime('%d/%m/%Y')})"
    else:
        m_dt = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", txt_norm)
        if m_dt:
            dia_i, mes_i = int(m_dt.group(1)), int(m_dt.group(2))
            ano_raw = m_dt.group(3)
            ano_i = int(ano_raw) if ano_raw else hoje.year
            if ano_i < 100:
                ano_i += 2000
            try:
                dt = datetime(ano_i, mes_i, dia_i)
                data_venda = dt.strftime("%Y-%m-%d")
                data_label = dt.strftime("%d/%m/%Y")
            except ValueError:
                pass

    # 2. Identificação do Consumidor Final mencionado na frase
    consumidor_match = clientes[0] if clientes else {"id": 1, "nome": "Consumidor Balcão", "whatsapp": ""}
    consumidor_detectado = False
    for cl in clientes:
        nm_norm = _norm_txt(cl["nome"])
        partes = [p for p in nm_norm.split() if len(p) >= 3]
        if nm_norm in txt_norm or any(re.search(rf"\b{re.escape(pt)}\b", txt_norm) for pt in partes[:1]):
            consumidor_match = cl
            consumidor_detectado = True
            break

    # 3. Extração multi-item (protegendo nomes compostos antes de dividir por 'e' / ',')
    txt_clean = re.sub(r"argan\s*(?:e|&)\s*ojon", "argan_ojon", txt_norm)
    txt_clean = re.sub(r"cedro\s*(?:e|&)\s*menta", "cedro_menta", txt_clean)
    segmentos = [s.strip() for s in re.split(r"[,;\n+]+|\s+e\s+", txt_clean) if s.strip()]

    encontrados = {}
    for seg in segmentos:
        prod_hit = None
        # Match exato por SKU ou EAN-13
        for p in produtos:
            if p["sku"].lower() in seg or p["ean13"] in seg:
                prod_hit = p
                break
        # Match por palavras-chave oficiais
        if not prod_hit:
            melhor_score = 0
            for p in produtos:
                kws = list(_SKU_KEYWORDS.get(p["sku"], []))
                kws += [w for w in _norm_txt(p["nome"]).split() if len(w) >= 4]
                score = sum(1 for kw in set(kws) if kw in seg)
                if score > melhor_score:
                    melhor_score = score
                    prod_hit = p
        if prod_hit:
            # Remove SKU/EAN antes de extrair quantidade para não confundir dígitos do código
            seg_sem_cod = seg.replace(prod_hit["sku"].lower(), " ").replace(prod_hit["ean13"], " ")
            seg_sem_cod = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", seg_sem_cod)
            qtd = _extrair_qtd_segmento(seg_sem_cod)
            sku = prod_hit["sku"]
            if sku in encontrados:
                encontrados[sku]["qtd"] += qtd
            else:
                encontrados[sku] = {"prod": prod_hit, "qtd": qtd}

    if not encontrados:
        return jsonify({
            "ok": False,
            "erro": "Nenhum produto oficial do catálogo Lumina Pro foi reconhecido nesse áudio/texto. "
                    "Mencione o nome (ex: Pomada Matte, Shampoo Keratin, Máscara Argan, Progressiva, Óleo Barba, Finalizador), SKU ou EAN-13.",
        }), 200

    itens_resp = []
    tot_qtd = 0
    tot_venda = 0.0
    tot_bonus = 0.0
    tot_cb = 0.0
    alertas_prev = []

    for sku, info in encontrados.items():
        p = info["prod"]
        q = int(info["qtd"])
        ia = ia_map.get(sku, {})
        est_antes = int(ia.get("estoque_atual", 0))
        giro = float(ia.get("vel_dia", 0.3) or 0.3)
        est_depois = max(0, est_antes - q)
        dias_depois = round(est_depois / giro, 1) if giro > 0 else 99.0
        if est_depois <= 0:
            risco_depois = "RUPTURA"
        elif dias_depois <= 7:
            risco_depois = "CRITICO"
        elif dias_depois <= 15:
            risco_depois = "ATENCAO"
        else:
            risco_depois = "SAUDAVEL"

        v_venda = round(float(p["preco_sugerido_b2c"]) * q, 2)
        v_bonus = round(float(p["bonus_sellout_master"]) * mult * q, 2)
        v_cb = round(float(p["cashback_consumidor_loja"]) * q, 2)

        tot_qtd += q
        tot_venda = round(tot_venda + v_venda, 2)
        tot_bonus = round(tot_bonus + v_bonus, 2)
        tot_cb = round(tot_cb + v_cb, 2)

        item_obj = {
            "sku": sku,
            "ean13": p["ean13"],
            "nome": p["nome"],
            "qtd": q,
            "preco_unit": float(p["preco_sugerido_b2c"]),
            "valor_venda": v_venda,
            "bonus_loja": v_bonus,
            "cashback_cliente": v_cb,
            "estoque_antes": est_antes,
            "estoque_depois": est_depois,
            "dias_depois": dias_depois,
            "risco_depois": risco_depois,
            "sugestao_ia": int(ia.get("sugestao_ia", 0) or max(12, int(round(giro * 30)))),
        }
        itens_resp.append(item_obj)
        if risco_depois in ("RUPTURA", "CRITICO", "ATENCAO"):
            alertas_prev.append(item_obj)

    estoque_virtual_ok = int(loja["estoque_virtual_sellout"] or 0) >= tot_qtd
    return jsonify({
        "ok": True,
        "texto_original": texto_raw,
        "data_venda": data_venda,
        "data_label": data_label,
        "consumidor": consumidor_match,
        "consumidor_detectado": consumidor_detectado,
        "tier_nome": tier_now["nome"],
        "tier_mult": mult,
        "estoque_virtual_atual": int(loja["estoque_virtual_sellout"] or 0),
        "estoque_virtual_ok": estoque_virtual_ok,
        "itens": itens_resp,
        "tot_qtd": tot_qtd,
        "tot_venda": tot_venda,
        "tot_bonus": tot_bonus,
        "tot_cb": tot_cb,
        "alertas_prev": alertas_prev,
    })


@app.route("/api/loja/venda-ia-confirmar", methods=["POST"])
@login_required
def api_loja_venda_ia_confirmar():
    """
    Confirma a venda interpretada por Voz / WhatsApp IA:
    - Baixa todos os SKUs identificados do estoque real da loja
    - Credita Bônus Sell-Out da Loja (com multiplicador do Nível) e Cashback do Consumidor
    - Registra no Wallet Ledger e no Log Oficial WhatsApp/n8n
    - Recalcula IA de Ruptura e devolve mensagem inteligente de reposição
    """
    data = request.get_json(silent=True) or {}
    dist_id = int(data.get("distribuidor_id") or session.get("distribuidor_id") or 1)
    data_venda = (data.get("data_venda") or datetime.now().strftime("%Y-%m-%d")).strip()
    cf_id = int(data.get("cliente_final_id") or 1)
    texto_orig = (data.get("texto_original") or "").strip()
    canal = (data.get("canal") or "VOZ_WHATSAPP_IA").strip().upper()
    itens_in = data.get("itens") or []

    if not itens_in:
        return jsonify({"ok": False, "erro": "Nenhum item informado para confirmação."}), 400

    conn = get_db()
    loja = conn.execute("SELECT * FROM distribuidores WHERE id = ? AND ativo = 1", (dist_id,)).fetchone()
    if not loja:
        conn.close()
        return jsonify({"ok": False, "erro": "Distribuidor não encontrado."}), 404

    consumidor = conn.execute("SELECT * FROM clientes_finais WHERE id = ?", (cf_id,)).fetchone()
    if not consumidor:
        consumidor = conn.execute("SELECT * FROM clientes_finais ORDER BY id LIMIT 1").fetchone()
        cf_id = consumidor["id"]

    prods_by_sku = {r["sku"].upper(): dict(r) for r in conn.execute("SELECT * FROM produtos WHERE ativo = 1").fetchall()}

    itens_validos = []
    tot_qtd = 0
    for it in itens_in:
        sku = str(it.get("sku") or "").strip().upper()
        q = max(0, int(it.get("qtd") or 0))
        if q > 0 and sku in prods_by_sku:
            itens_validos.append((prods_by_sku[sku], q))
            tot_qtd += q

    if not itens_validos:
        conn.close()
        return jsonify({"ok": False, "erro": "Nenhum produto oficial válido para confirmar."}), 400

    estq_tot = int(loja["estoque_virtual_sellout"] or 0)
    if estq_tot < tot_qtd:
        conn.close()
        return jsonify({
            "ok": False,
            "erro": f"BLOQUEIO DE ESTOQUE: {loja['nome_fantasia']} possui {estq_tot} un. no Estoque Virtual (tentativa de baixar {tot_qtd} un.). Faça um pedido para a Fábrica primeiro!"
        }), 400

    tier_now = calcular_nivel_distribuidor(conn, loja["id"])
    mult = float(tier_now["mult_sellout"])
    hora_now = datetime.now().strftime("%H:%M")
    data_hora_reg = f"{data_venda} {hora_now}"
    operador = session.get("user_name") or loja["responsavel"]

    protocolos = []
    tot_venda = 0.0
    tot_bonus = 0.0
    tot_cb = 0.0
    resumo_itens_txt = []

    for prod, qtd in itens_validos:
        val_venda = round(float(prod["preco_sugerido_b2c"]) * qtd, 2)
        bonus_loja = round(float(prod["bonus_sellout_master"]) * mult * qtd, 2)
        cb_cliente = round(float(prod["cashback_consumidor_loja"]) * qtd, 2)
        max_v = conn.execute("SELECT COALESCE(MAX(id), 0) FROM vendas_b2c").fetchone()[0]
        protocolo = f"ZAP-{datetime.now().year}-{max_v + 1:04d}"
        protocolos.append(protocolo)
        resumo_itens_txt.append(f"{qtd}x {prod['sku']} ({prod['nome'].split()[0]})")

        tot_venda = round(tot_venda + val_venda, 2)
        tot_bonus = round(tot_bonus + bonus_loja, 2)
        tot_cb = round(tot_cb + cb_cliente, 2)

        conn.execute("""
            INSERT INTO vendas_b2c (
                protocolo, data_hora, distribuidor_id, cliente_final_id, produto_ean,
                produto_nome, quantidade, valor_venda, metodo_captura, evidencia_arquivo,
                bonus_master_loja, cashback_loja_consumidor, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'VALIDADO')
        """, (protocolo, data_hora_reg, loja["id"], cf_id, prod["ean13"], prod["nome"], qtd, val_venda, canal, bonus_loja, cb_cliente))

        conn.execute("""
            UPDATE distribuidores
            SET estoque_virtual_sellout = MAX(0, estoque_virtual_sellout - ?),
                saldo_sellout_master = ROUND(saldo_sellout_master + ?, 2)
            WHERE id = ?
        """, (qtd, bonus_loja, loja["id"]))

        cart = conn.execute(
            "SELECT id FROM carteiras_consumidor_loja WHERE cliente_final_id = ? AND distribuidor_id = ?",
            (cf_id, loja["id"])
        ).fetchone()
        if cart:
            conn.execute("""
                UPDATE carteiras_consumidor_loja
                SET saldo_disponivel = ROUND(saldo_disponivel + ?, 2),
                    total_acumulado = ROUND(total_acumulado + ?, 2),
                    ultima_movimentacao = ?
                WHERE id = ?
            """, (cb_cliente, cb_cliente, data_hora_reg, cart["id"]))
        else:
            conn.execute("""
                INSERT INTO carteiras_consumidor_loja (
                    cliente_final_id, distribuidor_id, saldo_disponivel, total_acumulado, total_resgatado, ultima_movimentacao
                ) VALUES (?, ?, ?, ?, 0.00, ?)
            """, (cf_id, loja["id"], cb_cliente, cb_cliente, data_hora_reg))

        conn.execute("""
            INSERT INTO wallet_ledger (
                data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
                loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
            ) VALUES (?, 'COFRE_1_MASTER_LOJA', 'CREDITO_SELLOUT', 'DISTRIBUIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, ?)
        """, (
            data_hora_reg, loja["id"], loja["nome_fantasia"], loja["codigo_loja"], bonus_loja, protocolo,
            f"Venda Voz/WhatsApp IA: {qtd}x {prod['sku']} · Nível {tier_now['nome']} ({mult:.2f}x)",
            operador
        ))
        conn.execute("""
            INSERT INTO wallet_ledger (
                data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
                loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
            ) VALUES (?, 'COFRE_2_LOJA_CONSUMIDOR', 'CREDITO_B2C_LOJA', 'CONSUMIDOR', ?, ?, ?, ?, 'CREDITO_SISTEMA', ?, ?, ?)
        """, (
            data_hora_reg, cf_id, consumidor["nome"], loja["codigo_loja"], cb_cliente, protocolo,
            f"Cashback Voz/WhatsApp IA na loja {loja['nome_fantasia']} ({qtd}x {prod['sku']})",
            operador
        ))

    # Recalcula IA de Ruptura imediatamente após baixa
    skus_pos, res_pos = calcular_estoque_preditivo_loja(conn, loja["id"])
    skus_vendidos = {p["sku"] for p, _ in itens_validos}
    alertas_ruptura = [
        {
            "sku": s["sku"],
            "nome": s["nome"],
            "estoque_atual": s["estoque_atual"],
            "dias_cobertura": round(float(s["dias_cobertura"]), 1),
            "data_ruptura": s["data_ruptura"],
            "risco": s["risco"],
            "sugestao_ia": int(s["sugestao_ia"]),
        }
        for s in skus_pos
        if (s["sku"] in skus_vendidos or s["risco"] in ("RUPTURA", "CRITICO")) and s["risco"] in ("RUPTURA", "CRITICO", "ATENCAO")
    ]

    novo_est_virt = conn.execute("SELECT estoque_virtual_sellout FROM distribuidores WHERE id = ?", (loja["id"],)).fetchone()[0]

    msg_webhook = (
        f"[VOZ/WHATSAPP IA] Áudio recebido: \"{texto_orig[:120]}\" -> Lançado: {', '.join(resumo_itens_txt)} "
        f"({tot_qtd} un. · R$ {tot_venda:,.2f} · Bônus Loja +R$ {tot_bonus:,.2f} · Cashback {consumidor['nome'].split()[0]} +R$ {tot_cb:,.2f})."
    )
    _registrar_webhook(conn, loja["nome_fantasia"], loja["whatsapp"], "VENDA_VOZ_WHATSAPP_IA", msg_webhook)
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "protocolos": protocolos,
        "resumo_itens": ", ".join(resumo_itens_txt),
        "tot_qtd": tot_qtd,
        "tot_venda": tot_venda,
        "tot_bonus": tot_bonus,
        "tot_cb": tot_cb,
        "consumidor_nome": consumidor["nome"],
        "novo_estoque_virtual": int(novo_est_virt),
        "alertas_ruptura": alertas_ruptura,
        "sug_qtd_total": int(res_pos.get("sug_qtd_total", 0)),
    })


if __name__ == "__main__":
    print("✨ LUMINA PRO — CRM & Cashback B2B2C rodando na porta 5800...")
    app.run(host="0.0.0.0", port=5800, debug=False, threaded=True)
