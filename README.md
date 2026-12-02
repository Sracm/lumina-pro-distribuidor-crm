# Lumina Pro — Plataforma B2B2C de Fábrica, Portal Distribuidor, IA Anti-Ruptura & Cashback

Aplicação executiva **PWA Mobile-First & Desktop** em **Python / Flask + SQLite** conectando **Fábrica**, **Distribuidores / Lojas** e **Consumidores Finais** com controle financeiro independente e Inteligência Artificial preditiva de estoque.

## Principais Módulos
- **Fábrica Master (`/master`):** Painel executivo de ROI, vendas B2B por distribuidor e SKU com descontos (`R$` e `%`), liquidação via PIX/Dinheiro e **Aprovação Comercial de Pedidos (`/master/pedidos-recebidos`)** com forma/prazo/parcelas (`01x`–`06x`), `% de desconto`, comentários e recusa.
- **Torre de Controle IA — Previsão de Ruptura (`/master/ruptura-ia`):** Mapa de Calor Distribuidor × SKU, receita em risco (15 dias), previsão de dias de cobertura e alerta WhatsApp IA em 1 clique.
- **Portal do Distribuidor (`/loja`):** Níveis progressivos (`Bronze → Prata → Ouro → Diamante`), visão **Mês a Mês** (Pedidos, Vendas B2C e Extrato), **Fazer Pedido por SKU** (`/loja/fazer-pedido`) com busca livre de catálogo + PIX/Boleto/Cartão + À Vista/30/45/90d + `01x`–`06x`, e acompanhamento **Meus Pedidos** (`/loja/meus-pedidos`).
- **PDV Inteligente & Voz/WhatsApp IA (`/loja/registrar-venda`):** Baixa automática de estoque por SKU, EAN-13 (câmera ou leitor USB) ou **Voz / Áudio WhatsApp com IA**, disparando alerta imediato de reposição para a Fábrica.
- **BI Rankings com Cross-Filtering (`/analytics`):** Filtros de Loja, Ano e Mês, rankings clicáveis e matrizes **Mês a Mês** exportáveis em CSV.
- **App do Consumidor Final (`/app`):** Scanner EAN-13 pela câmera, carteiras exclusivas por loja e resgate no balcão.

## Como Executar Localmente
```bash
pip install -r requirements.txt
python app.py
```
Acesse em: `http://localhost:5800`
