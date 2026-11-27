"""Teste da página Voz sem serviços externos: validação do cadastro (LGPD), geração e mensagens de erro.

  python painel/tests/test_voz.py      (a partir da raiz do repositório; precisa de painel/requirements.txt)
"""
import asyncio
import io
import json
import os
import sys
from pathlib import Path

import httpx
from starlette.datastructures import UploadFile

for nome, valor in (("PAINEL_DSN_APP", "postgresql://x@localhost/x"), ("PAINEL_DSN_CONTEUDO", "postgresql://x@localhost/x"),
                    ("LITELLM_MASTER_KEY", "sk-master-de-teste"), ("VOZ_INTERNAL_KEY", "sk-voz-interna-teste")):
    os.environ.setdefault(nome, valor)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import voz  # noqa: E402
from app.rotas import voz as rota  # noqa: E402

falhas = 0


def ok(cond, msg):
    global falhas
    print(("OK    " if cond else "FALHA ") + msg)
    falhas += 0 if cond else 1


# --- Simulações: gateway de voz/LiteLLM, página, auditoria -------------------------------------------
chamadas: list[tuple[str, str, dict]] = []
respostas: dict[str, httpx.Response] = {}
auditados: list[tuple] = []


def falso_request(metodo, url, **kw):
    chamadas.append((metodo, url, kw))
    chave = f"{metodo} {url.split('://', 1)[1].split('/', 1)[1]}"
    resp = respostas.get(chave)
    if isinstance(resp, Exception):
        raise resp
    return resp or httpx.Response(500)


voz.httpx.request = falso_request
rota._modelos_voz = lambda: [{"nome": "voz-qwen", "motor": "qwen3-tts"}]
TOKEN_GROWTH = "a" * 64
rota.consultas.chaves = lambda: [
    {"token": TOKEN_GROWTH, "key_alias": "growth", "status": "ativa", "modelos_reais": ["voz-qwen", "faster"]},
    {"token": "b" * 64, "key_alias": "so-chat", "status": "ativa", "modelos_reais": ["faster"]},
    {"token": "c" * 64, "key_alias": "vencida", "status": "expirada", "modelos_reais": ["voz-qwen"]}]
rota._pagina = lambda request, **kw: {"pagina": True, **kw}
rota.auditoria.registrar = lambda *a, **k: auditados.append(a)
rota.auth.ip_cliente = lambda request: "10.3.0.9"
ADMIN = {"login": "admin.teste", "papel": "admin"}


def amostra(nome="a.wav", conteudo=b"RIFF....WAVE"):
    return UploadFile(file=io.BytesIO(conteudo), filename=nome)


async def cadastrar(**campos):
    base = {"audio": amostra(), "nome": "Narrador", "titular": "Fulano", "termo": "TERMO-1", "ref_text": "Olá.",
            "aceite": "1", "dono": ""}
    base.update(campos)
    return await rota.cadastrar(request=None, u=ADMIN, **base)


async def principal():
    # Cadastro: titular, termo e aceite são obrigatórios e nada chega ao serviço sem eles.
    for campo, valor, trecho in [("titular", "  ", "titular"), ("termo", "", "termo de autorização"),
                                 ("aceite", "", "autorização expressa"), ("audio", None, "amostra"),
                                 ("audio", amostra("a.txt"), "WAV, MP3, M4A")]:
        chamadas.clear()
        r = await cadastrar(**{campo: valor})
        ok(isinstance(r, dict) and r["status"] == 400 and any(trecho in e for e in r["erros"]) and not chamadas,
           f"cadastro sem {campo} válido: recusado antes de chamar o serviço")

    respostas["POST admin/vozes"] = httpx.Response(201, json={"id": "voz_0123456789abcdef", "duracao_s": 14.2})
    chamadas.clear(); auditados.clear()
    r = await cadastrar()
    metodo, url, kw = chamadas[-1]
    ok(r.status_code == 303 and "voz_0123456789abcdef" in r.headers.get("set-cookie", ""), "cadastro ok: volta com o voz_id")
    ok(kw["data"] == {"nome": "Narrador", "titular": "Fulano", "termo": "TERMO-1", "autorizacao": "true", "ref_text": "Olá.",
                      "operador": "admin.teste"},
       "cadastro sem chave escolhida: voz do painel, com os campos da API e o operador")
    ok(url.endswith("/admin/vozes") and kw["headers"]["Authorization"] == "Bearer sk-voz-interna-teste",
       "cadastro usa a rota interna /admin/vozes com a chave interna (nunca a master key)")
    ok(auditados and auditados[-1][0] == "voz_cadastrada" and auditados[-1][3] == "voz_0123456789abcdef",
       "cadastro fica na auditoria do painel")

    # Cadastro em nome de uma chave: só chaves ativas com modelo de voz.
    chamadas.clear()
    r = await cadastrar(dono=TOKEN_GROWTH)
    ok(r.status_code == 303 and chamadas[-1][2]["data"]["dono"] == TOKEN_GROWTH, "cadastro para a chave growth envia o dono")
    for token, motivo in [("b" * 64, "chave sem modelo de voz"), ("c" * 64, "chave expirada"), ("x", "token inexistente")]:
        chamadas.clear()
        r = await cadastrar(dono=token)
        ok(isinstance(r, dict) and r["status"] == 400 and not chamadas, f"cadastro recusado: {motivo}")

    # Lista: todas as vozes, com o nome da chave dona.
    respostas["GET admin/vozes"] = httpx.Response(200, json={"data": [
        {"id": "voz_1", "dono": TOKEN_GROWTH}, {"id": "voz_2", "dono": "painel"},
        {"id": "voz_3", "dono": voz.hashlib.sha256(b"sk-master-de-teste").hexdigest()}, {"id": "voz_4", "dono": "d" * 64}]})
    vozes_ = voz.listar()
    rota._rotular_donos(vozes_)
    ok([v["dono_nome"] for v in vozes_] == ["growth", "Painel", "Painel", "chave removida"],
       "lista mostra a chave dona (painel, master key antiga e chave apagada)")
    ok(vozes_[0]["dono_token"] == TOKEN_GROWTH and vozes_[1]["dono_token"] is None, "link só para chave existente")

    voz.VOZ_INTERNAL_KEY, guardada = "", voz.VOZ_INTERNAL_KEY
    try:
        voz.listar()
        ok(False, "sem VOZ_INTERNAL_KEY a lista avisa a configuração")
    except voz.ErroVoz as e:
        ok("VOZ_INTERNAL_KEY" in str(e), "sem VOZ_INTERNAL_KEY a lista avisa a configuração")
    voz.VOZ_INTERNAL_KEY = guardada

    respostas["POST admin/vozes"] = httpx.Response(400, json={"error": {"message": "A amostra tem 2.0 s; envie de 3 a 30 s."}})
    r = await cadastrar()
    ok(r["status"] == 400 and r["erros"] == ["A amostra tem 2.0 s; envie de 3 a 30 s."], "erro 400 do serviço mostrado ao usuário")

    # Geração
    respostas["POST v1/audio/speech"] = httpx.Response(200, content=b"ID3mp3", headers={"content-type": "audio/mpeg"})
    r = rota.gerar(request=None, u=ADMIN, modelo="voz-qwen", voz_id="voz_0123456789abcdef", texto="Olá!", formato="mp3")
    ok(r.status_code == 200 and r.body == b"ID3mp3" and r.media_type == "audio/mpeg", "geração devolve o áudio")
    ok(chamadas[-1][2]["json"] ==
       {"model": "voz-qwen", "input": "Olá!", "voice": "voz_0123456789abcdef", "response_format": "mp3"},
       "geração chama /v1/audio/speech do LiteLLM no formato OpenAI")
    ok("attachment" in r.headers["content-disposition"] and r.headers["content-disposition"].endswith('.mp3"'),
       "geração oferece download com extensão do formato")

    for status, trecho in [(401, "Chave inválida ou vencida"), (403, "não tem acesso ao modelo voz-qwen"),
                           (503, "Serviço de voz indisponível"), (429, "Limite de requisições")]:
        respostas["POST v1/audio/speech"] = httpx.Response(status, json={"error": {"message": "sk-master-de-teste vazou?"}})
        r = rota.gerar(request=None, u=ADMIN, modelo="voz-qwen", voz_id="voz_0123456789abcdef", texto="Olá", formato="wav")
        corpo = json.loads(r.body)
        ok(r.status_code == status and trecho in corpo["erro"] and "sk-" not in corpo["erro"],
           f"erro {status}: mensagem amigável sem a chave")
    respostas["POST v1/audio/speech"] = httpx.ReadTimeout("lento")
    r = rota.gerar(request=None, u=ADMIN, modelo="voz-qwen", voz_id="voz_0123456789abcdef", texto="Olá", formato="wav")
    ok(r.status_code == 504 and "demorou demais" in json.loads(r.body)["erro"], "timeout: mensagem de primeira chamada lenta")

    chamadas.clear()
    for campos, motivo in [({"formato": "ogg"}, "formato"), ({"texto": "  "}, "texto vazio"),
                           ({"modelo": "faster"}, "modelo que não é de voz"), ({"voz_id": ""}, "sem voz")]:
        base = {"modelo": "voz-qwen", "voz_id": "voz_0123456789abcdef", "texto": "Olá", "formato": "wav", **campos}
        r = rota.gerar(request=None, u=ADMIN, **base)
        ok(r.status_code == 400, f"geração recusada: {motivo}")
    ok(not chamadas, "pedidos inválidos não chegam ao gateway")


asyncio.run(principal())
print(f"\n{falhas} falha(s)")
sys.exit(1 if falhas else 0)
