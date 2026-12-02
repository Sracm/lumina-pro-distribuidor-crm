# -*- coding: utf-8 -*-
"""
Inicializador do Banco Relacional — LUMINA PRO CRM & Cashback B2B2C (Cosméticos)
Arquitetura: Dois Cofres Independentes + Estoque Virtual Anti-Fraude + Wallet Ledger Imutável
Amostragem rica: 10 Consumidores Finais + 6 Meses de Histórico B2C (Jul-Dez/2026) para BI Cross-Filter
"""
import os
import random
import sqlite3
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "cosmeticos_cashback.db")

SCHEMA_DDL = """
-- ============================================================================
-- SCHEMA SQL RELACIONAL — CRM & CASHBACK B2B & B2C
-- Compatível com SQLite / PostgreSQL / MariaDB
-- ============================================================================

CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    login TEXT NOT NULL UNIQUE,
    senha TEXT NOT NULL,
    perfil TEXT NOT NULL CHECK(perfil IN ('MASTER', 'DISTRIBUIDOR', 'CONSUMIDOR')),
    telefone TEXT,
    email TEXT,
    distribuidor_id INTEGER,
    cliente_final_id INTEGER,
    ativo INTEGER DEFAULT 1,
    criado_em TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS produtos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ean13 TEXT NOT NULL UNIQUE,
    sku TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    linha TEXT NOT NULL,
    volume TEXT NOT NULL,
    preco_atacado REAL NOT NULL,
    preco_sugerido_b2c REAL NOT NULL,
    bonus_sellout_master REAL NOT NULL DEFAULT 6.00,     -- Bônus Fábrica -> Distribuidor por venda B2C
    cashback_consumidor_loja REAL NOT NULL DEFAULT 4.50, -- Cashback Loja -> Consumidor Final
    cor_tag TEXT DEFAULT '#d97706',
    ativo INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS distribuidores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo_loja TEXT NOT NULL UNIQUE,
    razao_social TEXT NOT NULL,
    nome_fantasia TEXT NOT NULL,
    cnpj TEXT NOT NULL,
    segmento TEXT NOT NULL,
    cidade_uf TEXT NOT NULL,
    responsavel TEXT NOT NULL,
    whatsapp TEXT NOT NULL,
    chave_pix TEXT NOT NULL,
    estoque_virtual_sellout INTEGER NOT NULL DEFAULT 0,  -- TRAVA ANTI-FRAUDE
    saldo_b2b_master REAL NOT NULL DEFAULT 0.00,         -- Cashback B2B: 5% em pedidos >=50 un E >=R$1000
    saldo_sellout_master REAL NOT NULL DEFAULT 0.00,     -- Bônus de giro B2C pago pela Fábrica
    total_pago_master REAL NOT NULL DEFAULT 0.00,
    ativo INTEGER DEFAULT 1,
    criado_em TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pedidos_b2b (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    numero_pedido TEXT NOT NULL UNIQUE,
    distribuidor_id INTEGER NOT NULL,
    data_pedido TEXT NOT NULL,
    quantidade_total INTEGER NOT NULL,
    valor_total REAL NOT NULL,
    atingiu_meta_cashback INTEGER NOT NULL DEFAULT 0,
    percentual_cashback REAL NOT NULL DEFAULT 5.0,
    cashback_gerado REAL NOT NULL DEFAULT 0.00,
    itens_resumo TEXT,
    observacoes TEXT,
    criado_por TEXT,
    FOREIGN KEY(distribuidor_id) REFERENCES distribuidores(id)
);

CREATE TABLE IF NOT EXISTS clientes_finais (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    cpf TEXT NOT NULL UNIQUE,
    whatsapp TEXT NOT NULL,
    email TEXT,
    cidade_uf TEXT DEFAULT 'São Paulo - SP',
    criado_em TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS carteiras_consumidor_loja (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_final_id INTEGER NOT NULL,
    distribuidor_id INTEGER NOT NULL,
    saldo_disponivel REAL NOT NULL DEFAULT 0.00,
    total_acumulado REAL NOT NULL DEFAULT 0.00,
    total_resgatado REAL NOT NULL DEFAULT 0.00,
    ultima_movimentacao TEXT,
    UNIQUE(cliente_final_id, distribuidor_id),
    FOREIGN KEY(cliente_final_id) REFERENCES clientes_finais(id),
    FOREIGN KEY(distribuidor_id) REFERENCES distribuidores(id)
);

CREATE TABLE IF NOT EXISTS vendas_b2c (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    protocolo TEXT NOT NULL UNIQUE,
    data_hora TEXT NOT NULL,
    distribuidor_id INTEGER NOT NULL,
    cliente_final_id INTEGER NOT NULL,
    produto_ean TEXT NOT NULL,
    produto_nome TEXT NOT NULL,
    quantidade INTEGER NOT NULL DEFAULT 1,
    valor_venda REAL NOT NULL DEFAULT 79.90,
    metodo_captura TEXT NOT NULL,
    evidencia_arquivo TEXT,
    bonus_master_loja REAL NOT NULL,
    cashback_loja_consumidor REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'VALIDADO',
    FOREIGN KEY(distribuidor_id) REFERENCES distribuidores(id),
    FOREIGN KEY(cliente_final_id) REFERENCES clientes_finais(id)
);

CREATE TABLE IF NOT EXISTS wallet_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data_hora TEXT NOT NULL,
    cofre TEXT NOT NULL CHECK(cofre IN ('COFRE_1_MASTER_LOJA', 'COFRE_2_LOJA_CONSUMIDOR')),
    tipo_evento TEXT NOT NULL,
    entidade_tipo TEXT NOT NULL,
    entidade_id INTEGER NOT NULL,
    entidade_nome TEXT NOT NULL,
    loja_referencia TEXT,
    valor REAL NOT NULL,
    forma_pagamento TEXT,
    comprovante_ref TEXT,
    descricao TEXT NOT NULL,
    operador TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notificacoes_webhook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data_hora TEXT NOT NULL,
    canal TEXT NOT NULL DEFAULT 'WhatsApp / n8n',
    destinatario TEXT NOT NULL,
    telefone TEXT,
    evento TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    status_envio TEXT NOT NULL DEFAULT 'ENVIADO_SIMULADO'
);
"""


def init_database(reset=False):
    if reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.executescript(SCHEMA_DDL)

    # Garante colunas novas em bancos antigos sem reset
    cols_v = [r[1] for r in c.execute("PRAGMA table_info(vendas_b2c)")]
    if "quantidade" not in cols_v:
        c.execute("ALTER TABLE vendas_b2c ADD COLUMN quantidade INTEGER NOT NULL DEFAULT 1")
    if "valor_venda" not in cols_v:
        c.execute("ALTER TABLE vendas_b2c ADD COLUMN valor_venda REAL NOT NULL DEFAULT 79.90")

    if c.execute("SELECT COUNT(*) FROM produtos").fetchone()[0] > 0:
        conn.commit()
        conn.close()
        return

    rng = random.Random(20261202)
    now = datetime(2026, 12, 2, 11, 30)
    fmt = "%Y-%m-%d %H:%M"

    # 1. Produtos Cosméticos Profissionais (EAN-13 válidos)
    produtos = [
        ("7898612340011", "LUM-SH-01", "Shampoo Reconstrutor Keratin Gold 1L", "Linha Salão Pro", "1000ml", 34.00, 89.90, 7.00, 5.00, "#d97706"),
        ("7898612340028", "LUM-MS-02", "Máscara Nutrição Profunda Argan & Ojon 500g", "Linha Salão Pro", "500g", 38.00, 98.00, 8.00, 5.00, "#b45309"),
        ("7898612340035", "LUM-PR-03", "Progressiva Orgânica Liss Silk 1L", "Alisamento Pro", "1000ml", 62.00, 169.90, 8.00, 5.00, "#be185d"),
        ("7898612340042", "LUM-PM-04", "Pomada Modeladora Matte Barber Club 150g", "Linha Barber", "150g", 22.00, 54.90, 6.00, 4.00, "#0f172a"),
        ("7898612340059", "LUM-OL-05", "Óleo Hidratante de Barba Cedro & Menta 60ml", "Linha Barber", "60ml", 24.00, 59.90, 6.00, 4.00, "#047857"),
        ("7898612340066", "LUM-FN-06", "Sérum Finalizador Termoativado Shine 120ml", "Finalização", "120ml", 26.00, 68.00, 6.50, 4.50, "#7c3aed"),
    ]
    c.executemany("""
        INSERT INTO produtos (
            ean13, sku, nome, linha, volume, preco_atacado, preco_sugerido_b2c,
            bonus_sellout_master, cashback_consumidor_loja, cor_tag
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, produtos)

    # 2. Distribuidores / Lojas / Barbearias Parceiras
    distribuidores = [
        ("LJ-BARB01", "Império Prime Barbearia Ltda", "Barbearia Império Prime", "34.812.901/0001-44", "Barbearia Premium", "São Paulo - SP", "Ricardo Almeida", "(11) 98421-3310", "34.812.901/0001-44", 74, 184.00, 0.00, 320.00),
        ("LJ-SALAO02", "Studio Belle Hair Cosméticos ME", "Studio Belle Hair", "41.298.710/0001-18", "Salão & Loja", "Guarulhos - SP", "Fernanda Costa", "(11) 97112-8842", "financeiro@studiobelle.com.br", 62, 215.00, 0.00, 290.00),
        ("LJ-DIST03", "Bella Sul Distribuidora de Beleza Ltda", "Bella Sul Distribuidora", "29.501.442/0001-09", "Distribuidor Regional", "Campinas - SP", "Marcos Vinícius", "(19) 99201-4490", "29.501.442/0001-09", 118, 345.00, 0.00, 480.00),
        ("LJ-BARB04", "Don Navalha Barber Shop ME", "Don Navalha Barber Shop", "48.102.339/0001-72", "Barbearia", "Mogi das Cruzes - SP", "Thiago Santana", "(11) 96330-1920", "(11) 96330-1920", 0, 0.00, 0.00, 65.00),
    ]
    c.executemany("""
        INSERT INTO distribuidores (
            codigo_loja, razao_social, nome_fantasia, cnpj, segmento, cidade_uf,
            responsavel, whatsapp, chave_pix, estoque_virtual_sellout,
            saldo_b2b_master, saldo_sellout_master, total_pago_master
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, distribuidores)

    # 3. 10 Consumidores Finais (Amostragem Rica para Ranking & Balcão)
    clientes = [
        ("José Carlos Silva", "312.445.890-11", "(11) 99123-4401", "jose.silva@email.com", "São Paulo - SP"),
        ("Maria Eduarda Santos", "428.110.239-84", "(11) 98234-1109", "maria.santos@email.com", "Guarulhos - SP"),
        ("Pedro Henrique Lima", "399.772.104-55", "(11) 97345-8821", "pedro.lima@email.com", "São Paulo - SP"),
        ("Ulisses Ferreira Rocha", "285.619.440-20", "(19) 99456-7712", "ulisses.rocha@email.com", "Campinas - SP"),
        ("Carlos Eduardo Nogueira", "351.890.112-63", "(11) 96567-3390", "carlos.nogueira@email.com", "São Paulo - SP"),
        ("Juliana Mendes Oliveira", "419.228.501-09", "(11) 99811-2234", "juliana.mendes@email.com", "Guarulhos - SP"),
        ("Rodrigo Alves Pereira", "304.881.762-47", "(11) 98744-5510", "rodrigo.alves@email.com", "São Paulo - SP"),
        ("Beatriz Nascimento Costa", "462.109.334-18", "(19) 99188-6602", "beatriz.costa@email.com", "Campinas - SP"),
        ("Thiago Martins Souza", "377.540.918-92", "(11) 97612-9045", "thiago.martins@email.com", "São Paulo - SP"),
        ("Fernanda Ribeiro Lima", "405.613.287-30", "(11) 98320-7741", "fernanda.ribeiro@email.com", "Guarulhos - SP"),
    ]
    c.executemany("""
        INSERT INTO clientes_finais (nome, cpf, whatsapp, email, cidade_uf)
        VALUES (?, ?, ?, ?, ?)
    """, clientes)

    # 4. Usuários de Acesso (3 perfis)
    usuarios = [
        ("Diretoria Lumina Pro (Fábrica)", "master", "123456", "MASTER", "(11) 99900-1000", "diretoria@luminapro.com.br", None, None),
        ("Admin Sistema", "admin", "123456", "MASTER", "(11) 99900-1001", "admin@luminapro.com.br", None, None),
        ("Ricardo — Barbearia Império Prime", "barbearia", "123456", "DISTRIBUIDOR", "(11) 98421-3310", "ricardo@imperioprime.com.br", 1, None),
        ("Fernanda — Studio Belle Hair", "salao", "123456", "DISTRIBUIDOR", "(11) 97112-8842", "fernanda@studiobelle.com.br", 2, None),
        ("Marcos — Bella Sul Distribuidora", "distribuidor", "123456", "DISTRIBUIDOR", "(19) 99201-4490", "marcos@bellasul.com.br", 3, None),
        ("José Carlos Silva (Consumidor)", "jose", "123456", "CONSUMIDOR", "(11) 99123-4401", "jose.silva@email.com", None, 1),
        ("Maria Eduarda Santos (Consumidora)", "maria", "123456", "CONSUMIDOR", "(11) 98234-1109", "maria.santos@email.com", None, 2),
    ]
    c.executemany("""
        INSERT INTO usuarios (nome, login, senha, perfil, telefone, email, distribuidor_id, cliente_final_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, usuarios)

    # 5. Pedidos B2B Históricos (6 meses)
    pedidos = [
        ("PED-2026-0101", 1, "2026-07-12 10:15", 80, 2640.00, 1, 5.0, 132.00, "50x Pomada Matte + 30x Óleo Barba", "Meta atingida (>=50 un e >=R$1.000): 5% creditado em cashback B2B", "Diretoria Lumina Pro"),
        ("PED-2026-0102", 2, "2026-08-08 14:20", 65, 3420.00, 1, 5.0, 171.00, "35x Shampoo Keratin + 30x Progressiva Liss", "Meta atingida (>=50 un e >=R$1.000): 5% creditado em cashback B2B", "Diretoria Lumina Pro"),
        ("PED-2026-0103", 3, "2026-09-14 09:40", 120, 5880.00, 1, 5.0, 294.00, "Mix completo Linha Salão Pro e Finalização", "Meta atingida (>=50 un e >=R$1.000): 5% creditado em cashback B2B", "Diretoria Lumina Pro"),
        ("PED-2026-0104", 1, "2026-10-18 11:05", 72, 2480.00, 1, 5.0, 124.00, "40x Pomada Matte + 32x Óleo Barba", "Meta atingida (>=50 un e >=R$1.000): 5% creditado em cashback B2B", "Diretoria Lumina Pro"),
        ("PED-2026-0105", 2, "2026-11-11 15:30", 60, 3300.00, 1, 5.0, 165.00, "30x Máscara Argan + 30x Shampoo Keratin", "Meta atingida (>=50 un e >=R$1.000): 5% creditado em cashback B2B", "Diretoria Lumina Pro"),
        ("PED-2026-0106", 1, "2026-11-26 16:10", 30, 780.00, 0, 5.0, 0.00, "30x Sérum Finalizador (reposição rápida)", "Abaixo da meta (30 un / R$ 780): Estoque Virtual abastecido, sem cashback B2B", "Diretoria Lumina Pro"),
        ("PED-2026-0107", 3, "2026-12-01 09:15", 90, 4120.00, 1, 5.0, 206.00, "Reposição de Dezembro - Mix Completo", "Meta atingida (>=50 un e >=R$1.000): 5% creditado em cashback B2B", "Diretoria Lumina Pro"),
    ]
    c.executemany("""
        INSERT INTO pedidos_b2b (
            numero_pedido, distribuidor_id, data_pedido, quantidade_total, valor_total,
            atingiu_meta_cashback, percentual_cashback, cashback_gerado, itens_resumo, observacoes, criado_por
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, pedidos)

    # 6. Gerar 84 Vendas B2C Realistas ao longo de 6 meses (Jul/2026 a Dez/2026) entre os 10 Consumidores!
    # Distribuição natural: alguns clientes compram muito (Top VIPs), outros médio, todos com histórico consistente.
    cliente_loja_pref = {
        1: 1,  # José -> Império Prime (VIP)
        2: 2,  # Maria -> Studio Belle (VIP)
        3: 1,  # Pedro -> Império Prime
        4: 3,  # Ulisses -> Bella Sul (VIP)
        5: 1,  # Carlos -> Império Prime
        6: 2,  # Juliana -> Studio Belle
        7: 1,  # Rodrigo -> Império Prime
        8: 3,  # Beatriz -> Bella Sul
        9: 1,  # Thiago -> Império Prime
        10: 2, # Fernanda -> Studio Belle
    }
    pesos_clientes = [1, 1, 1, 2, 2, 2, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 7, 8, 9, 10]
    pesos_produtos = [0, 0, 1, 1, 2, 3, 3, 3, 4, 4, 5]  # Pomada, Shampoo, Máscara, Óleo lideram

    meses_config = [
        (2026, 7, 11),
        (2026, 8, 13),
        (2026, 9, 14),
        (2026, 10, 16),
        (2026, 11, 19),
        (2026, 12, 11),  # 1º e 2 de Dezembro (pico início de mês)
    ]

    carteiras_acc = {}  # (cf_id, dist_id) -> {"acum": 0, "resg": 0, "last": ""}
    sellout_por_loja = {1: 0.0, 2: 0.0, 3: 0.0}
    vendas_rows = []
    ledger_rows = []
    seq_v = 0

    for ano, mes, qtd_vendas_mes in meses_config:
        max_dia = 2 if (ano == 2026 and mes == 12) else 27
        for _ in range(qtd_vendas_mes):
            seq_v += 1
            cf_id = rng.choice(pesos_clientes)
            dist_id = cliente_loja_pref[cf_id]
            # 15% de chance do cliente comprar em outra loja também
            if rng.random() < 0.15:
                dist_id = rng.choice([1, 2, 3])
            p_idx = rng.choice(pesos_produtos)
            p = produtos[p_idx]  # (ean, sku, nome, linha, vol, atac, b2c, bonus_m, cb_c, cor)
            dia = rng.randint(1, max_dia)
            hora = rng.randint(9, 20)
            minu = rng.choice([5, 12, 18, 25, 34, 42, 51])
            dt_str = f"{ano}-{mes:02d}-{dia:02d} {hora:02d}:{minu:02d}"
            proto = f"SELL-2026-{seq_v:04d}"
            metodo = rng.choice(["CAMERA_EAN13", "CAMERA_EAN13", "FOTO_UPLOAD"])
            qtd_u = rng.choices([1, 2], weights=[82, 18])[0]
            val_v = round(p[6] * qtd_u, 2)
            bonus_m = round(p[7] * qtd_u, 2)
            cb_c = round(p[8] * qtd_u, 2)

            vendas_rows.append((proto, dt_str, dist_id, cf_id, p[0], p[2], qtd_u, val_v, metodo, None, bonus_m, cb_c, "VALIDADO"))
            sellout_por_loja[dist_id] = round(sellout_por_loja[dist_id] + bonus_m, 2)

            key = (cf_id, dist_id)
            if key not in carteiras_acc:
                carteiras_acc[key] = {"acum": 0.0, "resg": 0.0, "last": dt_str}
            carteiras_acc[key]["acum"] = round(carteiras_acc[key]["acum"] + cb_c, 2)
            if dt_str > carteiras_acc[key]["last"]:
                carteiras_acc[key]["last"] = dt_str

    c.executemany("""
        INSERT INTO vendas_b2c (
            protocolo, data_hora, distribuidor_id, cliente_final_id, produto_ean,
            produto_nome, quantidade, valor_venda, metodo_captura, evidencia_arquivo,
            bonus_master_loja, cashback_loja_consumidor, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, vendas_rows)

    # Atualiza saldo_sellout_master das lojas (parte pendente pós-liquidações)
    for did, tot_s in sellout_por_loja.items():
        pendente_s = round(tot_s * 0.35, 2)
        c.execute("UPDATE distribuidores SET saldo_sellout_master = ? WHERE id = ?", (pendente_s, did))

    # Popula carteiras Cofre 2 (com alguns resgates parciais realistas para os 10 clientes!)
    for (cf_id, dist_id), info in carteiras_acc.items():
        resg = round(min(info["acum"] * 0.30, 15.00), 2) if info["acum"] >= 12.0 else 0.0
        disp = round(max(0.0, info["acum"] - resg), 2)
        c.execute("""
            INSERT INTO carteiras_consumidor_loja (
                cliente_final_id, distribuidor_id, saldo_disponivel, total_acumulado, total_resgatado, ultima_movimentacao
            ) VALUES (?, ?, ?, ?, ?, ?)
        """, (cf_id, dist_id, disp, info["acum"], resg, info["last"]))

    # 7. Wallet Ledger Imutável (amostra auditável dos Dois Cofres)
    ledger_rows = [
        ("2026-10-18 11:05", "COFRE_1_MASTER_LOJA", "CREDITO_B2B_5PCT", "DISTRIBUIDOR", 1, "Barbearia Império Prime", "LJ-BARB01", 124.00, "CREDITO_SISTEMA", "PED-2026-0104", "Cashback B2B 5% sobre pedido de 72 un. (R$ 2.480,00)", "Diretoria Lumina Pro"),
        ("2026-11-11 15:30", "COFRE_1_MASTER_LOJA", "CREDITO_B2B_5PCT", "DISTRIBUIDOR", 2, "Studio Belle Hair", "LJ-SALAO02", 165.00, "CREDITO_SISTEMA", "PED-2026-0105", "Cashback B2B 5% sobre pedido de 60 un. (R$ 3.300,00)", "Diretoria Lumina Pro"),
        ("2026-11-20 14:10", "COFRE_1_MASTER_LOJA", "LIQUIDACAO_PIX", "DISTRIBUIDOR", 1, "Barbearia Império Prime", "LJ-BARB01", -185.00, "PIX", "PIX-884192", "Liquidação mensal de cashback B2B via chave CNPJ", "Diretoria Lumina Pro"),
        ("2026-11-25 16:40", "COFRE_1_MASTER_LOJA", "LIQUIDACAO_DINHEIRO", "DISTRIBUIDOR", 2, "Studio Belle Hair", "LJ-SALAO02", -240.00, "DINHEIRO", "REC-DIN-4092", "Pagamento em dinheiro vivo assinado em recibo na entrega", "Diretoria Lumina Pro"),
        ("2026-12-01 09:15", "COFRE_1_MASTER_LOJA", "CREDITO_B2B_5PCT", "DISTRIBUIDOR", 3, "Bella Sul Distribuidora", "LJ-DIST03", 206.00, "CREDITO_SISTEMA", "PED-2026-0107", "Cashback B2B 5% sobre pedido de 90 un. (R$ 4.120,00)", "Diretoria Lumina Pro"),
        ("2026-12-02 09:30", "COFRE_1_MASTER_LOJA", "CREDITO_SELLOUT", "DISTRIBUIDOR", 1, "Barbearia Império Prime", "LJ-BARB01", 7.00, "CREDITO_SISTEMA", "SELL-2026-0084", "Bônus de giro sell-out validado via câmera EAN-13", "Motor Anti-Fraude"),
        ("2026-12-02 09:30", "COFRE_2_LOJA_CONSUMIDOR", "CREDITO_B2C_LOJA", "CONSUMIDOR", 1, "José Carlos Silva", "LJ-BARB01", 5.00, "CREDITO_SISTEMA", "SELL-2026-0084", "Cashback fidelidade travado na loja Barbearia Império Prime", "App Consumidor"),
        ("2026-12-02 10:15", "COFRE_2_LOJA_CONSUMIDOR", "RESGATE_BALCAO", "CONSUMIDOR", 1, "José Carlos Silva", "LJ-BARB01", -10.00, "DESCONTO_BALCAO", "VOUCH-9021", "Desconto aplicado no balcão da Barbearia Império Prime", "Ricardo Almeida"),
    ]
    c.executemany("""
        INSERT INTO wallet_ledger (
            data_hora, cofre, tipo_evento, entidade_tipo, entidade_id, entidade_nome,
            loja_referencia, valor, forma_pagamento, comprovante_ref, descricao, operador
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, ledger_rows)

    # 8. Notificações Webhook / WhatsApp
    notifs = [
        ("2026-12-01 09:15", "WhatsApp / n8n", "Bella Sul Distribuidora", "(19) 99201-4490", "CASHBACK_B2B_LIBERADO", "Parabéns! Seu pedido PED-2026-0107 (90 un / R$ 4.120,00) liberou R$ 206,00 (5%) no seu saldo de cashback Lumina Pro!", "ENVIADO_SIMULADO"),
        ("2026-11-20 14:10", "WhatsApp / n8n", "Barbearia Império Prime", "(11) 98421-3310", "LIQUIDACAO_PIX_PAGA", "PIX confirmado! Enviamos R$ 185,00 (Comprovante PIX-884192) referente ao seu saldo de Cashback Lumina Pro.", "ENVIADO_SIMULADO"),
        ("2026-12-02 09:30", "WhatsApp / n8n", "José Carlos Silva", "(11) 99123-4401", "CASHBACK_B2C_CREDITADO", "Você ganhou R$ 5,00 de cashback na Barbearia Império Prime!", "ENVIADO_SIMULADO"),
    ]
    c.executemany("""
        INSERT INTO notificacoes_webhook (data_hora, canal, destinatario, telefone, evento, mensagem, status_envio)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, notifs)

    conn.commit()
    conn.close()
    print(f"[OK] Banco atualizado: 10 consumidores + {len(vendas_rows)} vendas B2C em 6 meses!")


if __name__ == "__main__":
    init_database(reset=True)
