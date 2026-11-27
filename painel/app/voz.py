"""Cliente do serviço de voz (forge-voz) para a página Voz do painel.

Mesmo mecanismo do Chat: as chaves ficam do lado do servidor (nunca vão ao navegador).
- Cadastro, lista e remoção de vozes: rota interna /admin/vozes do gateway de voz (http://voz:8000), com a
  chave interna VOZ_INTERNAL_KEY (a mesma do .env do forge-voz). O painel vê as vozes de TODAS as chaves
  sk- (cadastradas pela API ou por aqui) e pode cadastrar uma voz em nome de uma chave, para o consumidor
  usá-la direto na API.
- Geração: POST /v1/audio/speech no LiteLLM com a master key, como qualquer chamada. Aparece no consumo
  e nos Logs.

Erros viram ErroVoz com a mesma tabela de mensagens do cliente forge_voz.py (forge-voz/cliente).
"""
import hashlib
import os

import httpx

from .config import config

VOZ_URL = os.environ.get("VOZ_URL", "http://voz:8000").rstrip("/")
FORMATOS = {"wav": "audio/wav", "mp3": "audio/mpeg"}
# A primeira geração inclui a carga do modelo na GPU (~35 s; minutos se precisar baixar os pesos).
TIMEOUT_GERACAO = httpx.Timeout(600.0, connect=10.0)
_AUTORIZACAO = {"Authorization": f"Bearer {config.litellm_master_key}"}
VOZ_INTERNAL_KEY = os.environ.get("VOZ_INTERNAL_KEY", "").strip()
# Donos que significam "voz do painel": cadastradas aqui sem chave escolhida (ou pela master key, antes).
DONOS_PAINEL = {"painel", hashlib.sha256(config.litellm_master_key.encode()).hexdigest()}
_SEM_CHAVE_INTERNA = ("O painel não tem a chave do serviço de voz: copie VOZ_INTERNAL_KEY do .env do forge-voz "
                      "para o .env do apim-ollama e rode docker compose up -d painel.")


class ErroVoz(Exception):
    def __init__(self, mensagem: str, status: int | None = None):
        super().__init__(mensagem)
        self.status = status


def _detalhe(resposta: httpx.Response) -> str:
    try:
        erro = resposta.json().get("error") or resposta.json().get("detail") or {}
    except ValueError:
        return ""
    if isinstance(erro, dict):
        erro = erro.get("message") or ""
    return str(erro)[:300]


def mensagem_amigavel(status: int, detalhe: str = "", modelo: str | None = None) -> str:
    """Mesma tabela do cliente forge_voz.py. Nunca inclui a chave nem o corpo da requisição."""
    if status == 401:
        return "Chave inválida ou vencida. Confira a chave e o header Authorization: Bearer."
    if status == 403:
        return f"A chave não tem acesso ao modelo {modelo or 'de voz'}. Peça para liberar o modelo na chave."
    if status == 503:
        return "Serviço de voz indisponível no momento. Tente de novo em alguns minutos."
    if status == 429:
        return "Limite de requisições atingido. Aguarde um pouco e tente de novo."
    if status == 413:
        return "Arquivo grande demais. Envie uma amostra de 10 a 20 s (WAV mono ou MP3, até 5 MB)."
    if status in (400, 404, 422) and detalhe:
        return detalhe
    return f"Erro inesperado do serviço de voz (HTTP {status})."


def _chamar(metodo: str, url: str, *, modelo: str | None = None, timeout=None, interno: bool = False,
            **kwargs) -> httpx.Response:
    if interno and not VOZ_INTERNAL_KEY:
        raise ErroVoz(_SEM_CHAVE_INTERNA)
    cabecalhos = {"Authorization": f"Bearer {VOZ_INTERNAL_KEY}"} if interno else _AUTORIZACAO
    try:
        r = httpx.request(metodo, url, headers=cabecalhos, timeout=timeout or httpx.Timeout(30.0), **kwargs)
    except httpx.TimeoutException:
        raise ErroVoz("A geração demorou demais. A primeira chamada é mais lenta; tente novamente.") from None
    except httpx.HTTPError as e:
        raise ErroVoz(f"Serviço de voz indisponível no momento ({e.__class__.__name__}). "
                      "Tente de novo em alguns minutos.") from None
    if r.status_code >= 400:
        raise ErroVoz(mensagem_amigavel(r.status_code, _detalhe(r), modelo), r.status_code)
    return r


def listar() -> list[dict]:
    """Todas as vozes (de todas as chaves), com "dono" = hash da chave sk- ou "painel"."""
    return _chamar("GET", f"{VOZ_URL}/admin/vozes", interno=True).json().get("data", [])


def cadastrar(conteudo: bytes, nome_arquivo: str, tipo: str, *, nome: str, titular: str, termo: str,
              ref_text: str | None, dono: str | None = None, operador: str | None = None) -> dict:
    """dono = hash (token) da chave sk- que vai usar a voz; vazio = voz do painel."""
    dados = {"nome": nome, "titular": titular, "termo": termo, "autorizacao": "true"}
    if ref_text:
        dados["ref_text"] = ref_text
    if dono:
        dados["dono"] = dono
    if operador:
        dados["operador"] = operador
    return _chamar("POST", f"{VOZ_URL}/admin/vozes", data=dados, interno=True,
                   files={"audio": (nome_arquivo, conteudo, tipo)}, timeout=httpx.Timeout(60.0)).json()


def remover(voz_id: str, operador: str | None = None) -> dict:
    return _chamar("DELETE", f"{VOZ_URL}/admin/vozes/{voz_id}", interno=True,
                   params={"operador": operador} if operador else None).json()


def gerar(texto: str, voz_id: str, modelo: str, formato: str) -> bytes:
    corpo = {"model": modelo, "input": texto, "voice": voz_id, "response_format": formato}
    return _chamar("POST", f"{config.litellm_url}/v1/audio/speech", json=corpo, modelo=modelo,
                   timeout=TIMEOUT_GERACAO).content


def motores_carregados() -> dict[str, bool]:
    """{motor interno: carregado?} a partir do /saude do gateway de voz (rede interna, sem chave)."""
    try:
        motores = httpx.get(f"{VOZ_URL}/saude", timeout=5.0).json().get("motores", {})
    except (httpx.HTTPError, ValueError):
        return {}
    return {nome: (m or {}).get("estado") == "carregado" for nome, m in motores.items()}
