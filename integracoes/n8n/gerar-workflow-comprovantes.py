"""
Gera o workflow do n8n: comprovante no WhatsApp (Chatwoot) → OpenAI lê → IPTV Manager dá baixa.

    python gerar-workflow-comprovantes.py   →  Comprovantes-Chatwoot-IPTV.json (nesta pasta)

Edite este gerador e regere; não edite o JSON à mão.
Segredos não ficam aqui: o token do Chatwoot e o do IPTV vão no nó Config dentro do n8n,
e a chave da OpenAI na credencial "OpenAi" que o n8n já tem.
"""
import json
import os
import uuid

AQUI = os.path.dirname(os.path.abspath(__file__))
CFG = "$('Config').first().json"
CW = "{{ " + CFG + ".chatwoot_url }}/api/v1/accounts/{{ " + CFG + ".account_id }}"


def nid():
    return str(uuid.uuid4())


class WF:
    def __init__(self, name):
        self.name, self.nodes, self.conn = name, [], {}

    def add(self, node):
        node.setdefault("id", nid())
        self.nodes.append(node)
        return node["name"]

    def link(self, src, dst, out=0):
        outs = self.conn.setdefault(src, {"main": []})["main"]
        while len(outs) <= out:
            outs.append([])
        outs[out].append({"node": dst, "type": "main", "index": 0})

    def dump(self, path):
        data = {"name": self.name, "nodes": self.nodes, "connections": self.conn,
                "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "all"},
                "pinData": {}}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def http(name, pos, method, url, headers=None, body=None, cred=None, on_error=None, file_out=False):
    p = {"method": method, "url": "=" + url, "options": {}}
    if headers:
        p["sendHeaders"] = True
        p["headerParameters"] = {"parameters": [{"name": k, "value": v} for k, v in headers]}
    if body:
        p["sendBody"] = True
        p["specifyBody"] = "json"
        p["jsonBody"] = "={{ JSON.stringify(" + body + ") }}"
    if file_out:
        p["options"] = {"response": {"response": {"responseFormat": "file", "outputPropertyName": "data"}}}
    n = {"name": name, "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2,
         "position": pos, "parameters": p}
    if cred:
        p["authentication"] = "predefinedCredentialType"
        p["nodeCredentialType"] = "openAiApi"
        n["credentials"] = {"openAiApi": {"id": "", "name": cred}}
    if on_error:
        n["onError"] = on_error
    return n


def code(name, pos, js, mode=None):
    p = {"jsCode": js.strip() + "\n"}
    if mode:
        p["mode"] = mode
    return {"name": name, "type": "n8n-nodes-base.code", "typeVersion": 2, "position": pos, "parameters": p}


def note(text, pos, w=560, h=320, color=None):
    n = {"name": "Nota " + nid()[:6], "type": "n8n-nodes-base.stickyNote", "typeVersion": 1,
         "position": pos, "parameters": {"content": text, "width": w, "height": h}}
    if color:
        n["parameters"]["color"] = color
    return n


CW_TOKEN = [("api_access_token", "={{ " + CFG + ".chatwoot_token }}")]

w = WF("Comprovantes WhatsApp → IPTV (baixa)")

w.add(note(
    "## Comprovantes → baixa no IPTV\n"
    "1. Preencha o nó **Config**: token do Chatwoot (Perfil › Token de acesso) e o "
    "`API_TOKEN_WHATSAPP` do IPTV.\n"
    "2. No nó **IA lê comprovante**, escolha a sua credencial da **OpenAI**.\n"
    "3. Ative e cole a **Production URL** do webhook no Chatwoot: Configurações › Integrações › "
    "Webhooks, evento **Mensagem criada**.\n"
    "4. Coloque a etiqueta do Config (padrão `baixa-automatica`) na **conversa ou no contato** "
    "dos clientes que entram no fluxo.\n\n"
    "Só lê anexos (imagem ou PDF) **recebidos** na caixa do Config (padrão *Celular*). "
    "O resultado vai como **nota privada** na conversa; o cliente só recebe resposta "
    "se `responder_cliente` estiver ligado e a baixa tiver sido feita.",
    [-1200, -460], 620, 360, 4))

w.add({"name": "Webhook Chatwoot", "type": "n8n-nodes-base.webhook", "typeVersion": 2,
       "position": [-1200, 0], "webhookId": nid(),
       "parameters": {"httpMethod": "POST", "path": "chatwoot-comprovantes", "options": {}}})

cfg_vals = [
    ("chatwoot_url", "https://chatwoot.losangosolucoes.com.br", "string"),
    ("account_id", 1, "number"),
    ("chatwoot_token", "COLE_AQUI_O_TOKEN_DO_CHATWOOT", "string"),
    ("caixa_nome", "Celular", "string"),
    ("etiqueta", "baixa-automatica", "string"),
    ("iptv_url", "https://tv.rdmon.com", "string"),
    ("iptv_token", "COLE_AQUI_O_API_TOKEN_WHATSAPP_DO_IPTV", "string"),
    ("modelo", "gpt-5.4-mini", "string"),
    ("responder_cliente", False, "boolean"),
    ("mensagem_cliente", "Pagamento recebido, obrigado! ✅", "string"),
]
w.add({"name": "Config", "type": "n8n-nodes-base.set", "typeVersion": 3.4, "position": [-980, 0],
       "parameters": {"assignments": {"assignments": [
           {"id": nid(), "name": k, "value": v, "type": t} for k, v, t in cfg_vals]}, "options": {}}})
w.link("Webhook Chatwoot", "Config")

w.add(code("Filtra Mensagem", [-760, 0], r"""
const b = $('Webhook Chatwoot').first().json.body || {};
const cfg = $('Config').first().json;
const inboxNome = String(b.inbox?.name || '').trim().toLowerCase();
let ca = b.content_attributes || {};
if (typeof ca === 'string') { try { ca = JSON.parse(ca); } catch (e) { ca = {}; } }

// No WhatsApp Web o aviso chega antes do arquivo ser anexado: a mensagem vem
// com media_kind e sem attachments. Os anexos são buscados depois na API.
const temMidia = (b.attachments || []).length > 0 || ['document', 'image'].includes(ca.media_kind);

const ok = b.event === 'message_created'
  && (b.message_type === 'incoming' || b.message_type === 0)
  && b.private !== true
  && inboxNome === String(cfg.caixa_nome).trim().toLowerCase()
  && temMidia;
if (!ok) return [];

const conv = b.conversation || {};
const remetente = b.sender || conv.meta?.sender || {};
return [{ json: {
  conversa_id: conv.id,
  mensagem_id: b.id,
  contato_id: remetente.id,
  whatsapp: remetente.phone_number || '',
  contato_nome: remetente.name || '',
  labels_conversa: Array.isArray(conv.labels) ? conv.labels : null,
  anexos_webhook: b.attachments || [],
} }];
"""))
w.link("Config", "Filtra Mensagem")

# Etiqueta: na conversa (vem no webhook) ou no contato (busca na API).
w.add(http("CW Etiquetas do Contato", [-540, 0], "GET",
           CW + "/contacts/{{ $json.contato_id }}/labels", headers=CW_TOKEN, on_error="continueRegularOutput"))
w.link("Filtra Mensagem", "CW Etiquetas do Contato")

w.add(code("Tem Etiqueta?", [-320, 0], r"""
const m = $('Filtra Mensagem').first().json;
const cfg = $('Config').first().json;
const alvo = String(cfg.etiqueta).trim().toLowerCase();
const doContato = ($json.payload || []).map(l => String(l).toLowerCase());
const daConversa = (m.labels_conversa || []).map(l => String(l).toLowerCase());
if (!doContato.includes(alvo) && !daConversa.includes(alvo)) return [];
return [{ json: m }];
"""))
w.link("CW Etiquetas do Contato", "Tem Etiqueta?")

w.add({"name": "Espera Anexo", "type": "n8n-nodes-base.wait", "typeVersion": 1.1, "position": [-100, 0],
       "webhookId": nid(), "parameters": {"amount": 6}})
w.link("Tem Etiqueta?", "Espera Anexo")

w.add(http("CW Busca Mensagens", [120, 0], "GET",
           CW + "/conversations/{{ $('Filtra Mensagem').first().json.conversa_id }}/messages",
           headers=CW_TOKEN, on_error="continueRegularOutput"))
w.link("Espera Anexo", "CW Busca Mensagens")

w.add(code("Separa Anexos", [340, 0], r"""
const m = $('Filtra Mensagem').first().json;
const cfg = $('Config').first().json;
const daApi = ($json.payload || []).find(x => Number(x.id) === Number(m.mensagem_id));
const brutos = (daApi?.attachments?.length ? daApi.attachments : m.anexos_webhook) || [];
const anexos = brutos.map(a => {
  let url = a.data_url || a.file_url || '';
  if (url && !/^https?:/i.test(url)) url = cfg.chatwoot_url + url;
  const nome = (url.split('?')[0].split('/').pop() || '').toLowerCase();
  const tipo = a.file_type || '';
  const pdf = String(a.extension || '').toLowerCase() === 'pdf' || nome.endsWith('.pdf') || /pdf/i.test(a.content_type || '');
  return { url, nome, tipo, pdf, id: a.id };
}).filter(a => a.url && (a.tipo === 'image' || a.pdf));
if (!anexos.length) {
  return [{ json: { falha: true, motivo: 'A mensagem não tinha imagem ou PDF legível (anexo não encontrado na API do Chatwoot).' } }];
}
// Um item por anexo
return anexos.map((a, i) => ({ json: { ...m, anexo: a,
  mensagem_ref: anexos.length > 1 ? `${m.mensagem_id}-${i + 1}` : String(m.mensagem_id) } }));
"""))
w.link("CW Busca Mensagens", "Separa Anexos")

w.add({"name": "Achou Anexo?", "type": "n8n-nodes-base.if", "typeVersion": 2.2, "position": [560, 0],
       "parameters": {"conditions": {
           "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
           "conditions": [{"id": nid(), "leftValue": "={{ $json.falha === true }}", "rightValue": "",
                           "operator": {"type": "boolean", "operation": "false", "singleValue": True}}],
           "combinator": "and"}, "looseTypeValidation": True, "options": {}}})
w.link("Separa Anexos", "Achou Anexo?")

w.add(http("Baixa Arquivo", [780, 0], "GET", "{{ $json.anexo.url }}", file_out=True,
           on_error="continueErrorOutput"))
w.link("Achou Anexo?", "Baixa Arquivo", 0)


SCHEMA = {
    "type": "object",
    "properties": {
        "eh_comprovante": {"type": "boolean"},
        "agendamento": {"type": "boolean"},
        "valor": {"type": "number"},
        "data_pagamento": {"type": "string"},
        "hora": {"type": "string"},
        "id_transacao": {"type": "string"},
        "tipo": {"type": "string", "enum": ["pix", "ted", "doc", "boleto", "deposito", "transferencia", "outro", ""]},
        "pagador_nome": {"type": "string"},
        "pagador_documento": {"type": "string"},
        "pagador_banco": {"type": "string"},
        "recebedor_nome": {"type": "string"},
        "recebedor_documento": {"type": "string"},
        "recebedor_chave": {"type": "string"},
        "recebedor_banco": {"type": "string"},
        "confianca": {"type": "string", "enum": ["alta", "media", "baixa"]},
        "observacao": {"type": "string"},
    },
    "additionalProperties": False,
}
SCHEMA["required"] = list(SCHEMA["properties"].keys())

PROMPT = (
    "Você recebe um arquivo enviado por um cliente no WhatsApp. Diga se é um comprovante de pagamento "
    "brasileiro (Pix, TED, DOC, boleto, depósito) e extraia os dados exatamente como aparecem.\n"
    "Regras:\n"
    "- eh_comprovante=false para qualquer outra coisa (foto, print de conversa, QR code, boleto ainda não pago, "
    "tela de cobrança). Nesse caso preencha o resto com vazio e valor 0.\n"
    "- agendamento=true se o documento for de agendamento/pagamento programado e não de pagamento concluído.\n"
    "- valor: número em reais com ponto decimal (R$ 1.234,56 → 1234.56). 0 se não achar.\n"
    "- data_pagamento no formato AAAA-MM-DD; hora HH:MM. Vazio se não achar.\n"
    "- id_transacao: no Pix é o ID/código da transação ou E2E (começa com E e tem 32 caracteres); "
    "em outros tipos, o número de autenticação/controle. Copie sem espaços. Vazio se não houver.\n"
    "- Documentos (CPF/CNPJ) e chave Pix: copie como aparecem, inclusive mascarados (***.123.456-**).\n"
    "- Não invente: campo que não está no arquivo fica vazio.\n"
    "- confianca: baixa se o arquivo estiver ilegível, cortado ou parecer editado; explique em observacao."
)

# O hash é calculado aqui: o nó Crypto do n8n descarta o arquivo depois de calcular.
w.add(code("Monta Pedido IA", [1200, -80], r"""
const crypto = require('crypto');
const SCHEMA = """ + json.dumps(SCHEMA, ensure_ascii=False) + r""";
const PROMPT = """ + json.dumps(PROMPT, ensure_ascii=False) + r""";
const cfg = $('Config').first().json;
const saida = [];
for (let i = 0; i < $input.all().length; i++) {
  const item = $input.all()[i];
  const bin = item.binary?.data;
  if (!bin) continue;
  const buf = await this.helpers.getBinaryDataBuffer(i, 'data');
  if (buf.length > 20 * 1024 * 1024) continue;  // grande demais para ser comprovante
  const mime = (bin.mimeType || '').toLowerCase();
  let bloco;
  if (mime.includes('pdf') || $('Separa Anexos').itemMatching(i).json.anexo?.pdf) {
    bloco = { type: 'input_file', filename: 'comprovante.pdf',
              file_data: 'data:application/pdf;base64,' + buf.toString('base64') };
  } else if (/^image\/(jpeg|png|gif|webp)$/.test(mime)) {
    bloco = { type: 'input_image', detail: 'high', image_url: `data:${mime};base64,` + buf.toString('base64') };
  } else {
    continue;
  }
  const origem = $('Separa Anexos').itemMatching(i).json;
  saida.push({ pairedItem: { item: i }, json: {
    ...origem,
    arquivo_hash: crypto.createHash('sha256').update(buf).digest('hex'),
    formato: bloco.type === 'input_file' ? 'pdf' : 'imagem',
    pedido: {
      model: cfg.modelo,
      input: [{ role: 'user', content: [bloco, { type: 'input_text', text: PROMPT }] }],
      text: { format: { type: 'json_schema', name: 'comprovante', strict: true, schema: SCHEMA } },
    },
  } });
}
return saida;
"""))
w.link("Baixa Arquivo", "Monta Pedido IA", 0)

w.add(http("IA lê comprovante", [1560, -80], "POST", "https://api.openai.com/v1/responses",
           body="$json.pedido", cred="OpenAi account", on_error="continueErrorOutput"))
w.nodes[-1]["parameters"]["options"] = {"timeout": 120000}
w.link("Monta Pedido IA", "IA lê comprovante")

w.add(code("Monta Comprovante", [1780, -160], r"""
const saida = [];
$input.all().forEach((item, i) => {
  const origem = $('Monta Pedido IA').itemMatching(i).json;
  const r = item.json;
  const partes = (r.output || []).filter(o => o.type === 'message').flatMap(o => o.content || []);
  const recusa = partes.find(c => c.type === 'refusal');
  const texto = partes.find(c => c.type === 'output_text')?.text;
  if (r.status !== 'completed' || !texto) {
    const motivo = recusa ? `IA recusou: ${recusa.refusal}`
      : `Leitura incompleta (${r.status || 'sem resposta'}${r.incomplete_details?.reason ? ': ' + r.incomplete_details.reason : ''})`;
    saida.push({ pairedItem: { item: i }, json: { falha: true, origem, motivo } });
    return;
  }
  let d;
  try { d = JSON.parse(texto); } catch (e) {
    saida.push({ pairedItem: { item: i }, json: { falha: true, origem, motivo: 'Resposta da IA não é JSON' } });
    return;
  }
  if (!d.eh_comprovante) return;  // foto comum: ignora em silêncio
  const vazio = v => (v === undefined || v === null || String(v).trim() === '') ? '' : String(v).trim();
  saida.push({ pairedItem: { item: i }, json: { origem, corpo: {
    whatsapp: origem.whatsapp,
    contato_nome: origem.contato_nome,
    conversa_id: String(origem.conversa_id ?? ''),
    mensagem_id: origem.mensagem_ref,
    anexo_url: origem.anexo.url,
    arquivo_hash: origem.arquivo_hash,
    valor: d.valor > 0 ? Number(d.valor).toFixed(2) : null,
    data_pagamento: /^\d{4}-\d{2}-\d{2}$/.test(d.data_pagamento || '') ? d.data_pagamento : null,
    id_transacao: vazio(d.id_transacao).replace(/\s+/g, ''),
    tipo: vazio(d.tipo),
    pagador_nome: vazio(d.pagador_nome),
    pagador_documento: vazio(d.pagador_documento),
    recebedor_nome: vazio(d.recebedor_nome),
    recebedor_documento: vazio(d.recebedor_documento),
    recebedor_chave: vazio(d.recebedor_chave),
    banco: vazio(d.pagador_banco),
    dados_extraidos: { ...d, formato: origem.formato, modelo: r.model },
  } } });
});
return saida;
"""))
w.link("IA lê comprovante", "Monta Comprovante", 0)

w.add({"name": "Leu?", "type": "n8n-nodes-base.if", "typeVersion": 2.2, "position": [2000, -160],
       "parameters": {"conditions": {
           "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
           "conditions": [{"id": nid(), "leftValue": "={{ $json.falha === true }}", "rightValue": "",
                           "operator": {"type": "boolean", "operation": "false", "singleValue": True}}],
           "combinator": "and"}, "looseTypeValidation": True, "options": {}}})
w.link("Monta Comprovante", "Leu?")

w.add(http("IPTV registra comprovante", [2220, -240], "POST",
           "{{ " + CFG + ".iptv_url }}/api/v1/comprovantes/",
           headers=[("X-Api-Token", "={{ " + CFG + ".iptv_token }}")], body="$json.corpo",
           on_error="continueErrorOutput"))
w.link("Leu?", "IPTV registra comprovante", 0)

w.add(code("Prepara Notas", [2440, -320], r"""
const cfg = $('Config').first().json;
const saida = [];
$input.all().forEach((item, i) => {
  const r = item.json;
  const origem = $('Leu?').itemMatching(i).json.origem || {};
  if (r.novo === false) return;  // webhook repetido: nota já foi postada
  saida.push({ json: { conversa_id: origem.conversa_id, nota: r.nota, privada: true } });
  if (cfg.responder_cliente && r.status === 'baixado') {
    saida.push({ json: { conversa_id: origem.conversa_id, nota: cfg.mensagem_cliente, privada: false } });
  }
});
return saida;
"""))
w.link("IPTV registra comprovante", "Prepara Notas", 0)

w.add(http("CW Nota", [2660, -320], "POST",
           CW + "/conversations/{{ $json.conversa_id }}/messages", headers=CW_TOKEN,
           body="{ content: $json.nota, message_type: 'outgoing', private: $json.privada }"))
w.link("Prepara Notas", "CW Nota")

# Falhas: arquivo não baixou, IA falhou, leitura ruim ou IPTV recusou → nota privada.
w.add(code("Prepara Falha", [2440, 120], r"""
let conversa = null;
try { conversa = $('Filtra Mensagem').first().json.conversa_id; } catch (e) {}
const j = $json;
const det = j.motivo || j.error?.message || j.message
  || (typeof j.error === 'string' ? j.error : JSON.stringify(j).slice(0, 400));
if (!conversa) return [];
return [{ json: { conversa_id: conversa, privada: true,
  nota: '⚠️ Não consegui processar o comprovante automaticamente. Confira e dê baixa manual.\nMotivo: ' + det } }];
""", mode="runOnceForEachItem"))
w.link("Baixa Arquivo", "Prepara Falha", 1)
w.link("Achou Anexo?", "Prepara Falha", 1)
w.link("IA lê comprovante", "Prepara Falha", 1)
w.link("Leu?", "Prepara Falha", 1)
w.link("IPTV registra comprovante", "Prepara Falha", 1)

w.add(http("CW Nota Falha", [2660, 120], "POST",
           CW + "/conversations/{{ $json.conversa_id }}/messages", headers=CW_TOKEN,
           body="{ content: $json.nota, message_type: 'outgoing', private: true }"))
w.link("Prepara Falha", "CW Nota Falha")

w.dump(os.path.join(AQUI, "Comprovantes-Chatwoot-IPTV.json"))
print("ok")
