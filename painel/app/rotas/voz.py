"""Voz: cadastro de vozes autorizadas e geração de áudio com os modelos de voz publicados (forge-voz).

Segue o padrão do Chat: master key do lado do servidor (app/voz.py), via de teste fora dos limites de
uma chave sk-. Cada geração é uma chamada real ao gateway e aparece no consumo e nos Logs.

Cadastrar e remover voz é só para admin e fica na auditoria: a voz é dado pessoal e exige titular,
referência do termo de autorização (LGPD) e o aceite explícito de quem cadastra.
"""
import asyncio
import time

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response

from .. import auditoria, autenticacao as auth, consultas, litellm, voz
from ..web import redirecionar, render

router = APIRouter(prefix="/voz")

_AMOSTRA_MAX_MB = 5
# O gateway converte com ffmpeg: qualquer formato comum de gravação (inclusive M4A do celular).
_EXTENSOES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg",
              ".flac": "audio/flac", ".webm": "audio/webm"}
_MAX_TEXTO = 3000


def _modelos_voz() -> list[dict]:
    """Modelos de voz publicados no gateway: nome público e motor interno (openai/qwen3-tts -> qwen3-tts)."""
    return [{"nome": m["nome"], "motor": m["interno"].removeprefix("openai/")}
            for m in litellm.modelos_gateway() if m.get("audio")]


def _chaves_de_voz(modelos: list[dict]) -> list[dict]:
    """Chaves sk- ativas com algum modelo de voz liberado: podem ser donas de uma voz cadastrada aqui."""
    nomes = {m["nome"] for m in modelos}
    return [{"token": k["token"], "alias": k["key_alias"] or k["token"][:12]} for k in consultas.chaves()
            if k["status"] in ("ativa", "expirando") and nomes & set(k["modelos_reais"])]


def _rotular_donos(vozes: list[dict]) -> None:
    """Troca o hash da chave dona pelo nome da chave (ou "Painel") para exibir na tabela."""
    nomes = {k["token"]: k["key_alias"] or k["token"][:12] for k in consultas.chaves()}
    for v in vozes:
        dono = v.get("dono") or ""
        v["dono_nome"] = "Painel" if dono in voz.DONOS_PAINEL else nomes.get(dono, "chave removida")
        v["dono_token"] = None if dono in voz.DONOS_PAINEL or dono not in nomes else dono


def _texto(valor: str, campo: str, maximo: int, erros: list[str], obrigatorio: bool = True) -> str:
    valor = (valor or "").strip()
    if obrigatorio and not valor:
        erros.append(f"Informe {campo}.")
    elif len(valor) > maximo:
        erros.append(f"{campo[0].upper()}{campo[1:]} aceita no máximo {maximo} caracteres.")
    return valor


def _pagina(request: Request, *, erros: list[str] | None = None, form: dict | None = None, status: int = 200):
    contexto = {"modelos": [], "vozes": [], "chaves_voz": [], "erro": None, "erros": erros or [],
                "form": form or {}, "amostra_max_mb": _AMOSTRA_MAX_MB, "max_texto": _MAX_TEXTO}
    try:
        contexto["modelos"] = _modelos_voz()
        contexto["chaves_voz"] = _chaves_de_voz(contexto["modelos"])
    except litellm.ErroLiteLLM as e:
        contexto["erro"] = str(e)
    try:
        contexto["vozes"] = voz.listar()
        _rotular_donos(contexto["vozes"])
    except voz.ErroVoz as e:
        contexto["erro"] = contexto["erro"] or str(e)
    return render(request, "voz.html", contexto, status=status)


@router.get("")
def pagina(request: Request, u: dict = Depends(auth.usuario_logado)):
    return _pagina(request)


@router.get("/estado.json")
def estado(request: Request, u: dict = Depends(auth.usuario_logado)):
    """{modelo público: carregado?} para o selo da tela (a primeira geração inclui a carga)."""
    try:
        carregados = voz.motores_carregados()
        return JSONResponse({m["nome"]: carregados.get(m["motor"], False) for m in _modelos_voz()})
    except litellm.ErroLiteLLM as e:
        return JSONResponse({"erro": str(e)}, status_code=502)


@router.post("/vozes")
async def cadastrar(request: Request, u: dict = Depends(auth.exigir_admin),
                    audio: UploadFile | None = File(None), nome: str = Form(""), titular: str = Form(""),
                    termo: str = Form(""), ref_text: str = Form(""), aceite: str = Form(""),
                    dono: str = Form("")):
    erros: list[str] = []
    form = {"nome": nome, "titular": titular, "termo": termo, "ref_text": ref_text, "dono": dono}
    dono = dono.strip()
    if dono:
        try:
            validos = {k["token"] for k in await asyncio.to_thread(_chaves_de_voz, _modelos_voz())}
        except litellm.ErroLiteLLM as e:
            validos, erros = set(), [str(e)]
        if dono not in validos and not erros:
            erros.append("A chave escolhida não existe mais ou não tem modelo de voz liberado.")
    nome = _texto(nome, "o nome da voz", 80, erros)
    titular = _texto(titular, "o titular da voz (quem cedeu a voz)", 120, erros)
    termo = _texto(termo, "a referência do termo de autorização", 200, erros)
    ref_text = _texto(ref_text, "a transcrição", 1000, erros, obrigatorio=False)
    if aceite != "1":
        erros.append("Confirme que há autorização expressa e por escrito do titular (termo assinado).")
    extensao = ("." + (audio.filename or "").rsplit(".", 1)[-1].lower()) if audio and "." in (audio.filename or "") else ""
    if audio is None or not audio.filename:
        erros.append("Envie a amostra de voz (WAV, MP3 ou M4A, de 10 a 20 s).")
    elif extensao not in _EXTENSOES:
        erros.append("A amostra deve ser WAV, MP3, M4A, OGG, FLAC ou WEBM.")
    conteudo = b""
    if audio is not None and not erros:
        conteudo = await audio.read(_AMOSTRA_MAX_MB * 1024 * 1024 + 1)
        if len(conteudo) > _AMOSTRA_MAX_MB * 1024 * 1024:
            erros.append(f"A amostra passa de {_AMOSTRA_MAX_MB} MB. Envie 10 a 20 s em WAV mono ou MP3.")
        elif not conteudo:
            erros.append("O arquivo de áudio está vazio.")
    if erros:
        return await asyncio.to_thread(_pagina, request, erros=erros, form=form, status=400)
    try:
        # Chamadas bloqueantes (httpx síncrono) fora do event loop, como no Chat.
        perfil = await asyncio.to_thread(voz.cadastrar, conteudo, audio.filename, _EXTENSOES[extensao], nome=nome,
                                         titular=titular, termo=termo, ref_text=ref_text or None,
                                         dono=dono or None, operador=u["login"])
    except voz.ErroVoz as e:
        return await asyncio.to_thread(_pagina, request, erros=[str(e)], form=form,
                                       status=e.status if e.status in (400, 413) else 502)
    await asyncio.to_thread(auditoria.registrar, "voz_cadastrada", u["login"], auth.ip_cliente(request), perfil["id"],
                            {"nome": nome, "titular": titular, "termo": termo, "duracao_s": perfil.get("duracao_s"),
                             "chave_dona": dono or "painel"})
    return redirecionar("/voz", f"Voz cadastrada: {perfil['id']} ({perfil.get('duracao_s', '?')} s de amostra).")


@router.post("/vozes/{voz_id}/remover")
def remover(request: Request, voz_id: str, u: dict = Depends(auth.exigir_admin)):
    try:
        voz.remover(voz_id[:40], operador=u["login"])
    except voz.ErroVoz as e:
        return redirecionar("/voz", str(e), "erro")
    auditoria.registrar("voz_removida", u["login"], auth.ip_cliente(request), voz_id[:40], {})
    return redirecionar("/voz", f"Voz {voz_id[:40]} removida (amostra e cadastro apagados).")


@router.post("/gerar")
def gerar(request: Request, u: dict = Depends(auth.usuario_logado), modelo: str = Form(""),
          voz_id: str = Form(""), texto: str = Form(""), formato: str = Form("mp3")):
    """Devolve o áudio (a tela toca e oferece download) ou {"erro": mensagem amigável}."""
    texto = texto.strip()
    if formato not in voz.FORMATOS:
        return JSONResponse({"erro": "Formato inválido: use WAV ou MP3."}, status_code=400)
    if not texto:
        return JSONResponse({"erro": "Escreva o texto a ser narrado."}, status_code=400)
    if len(texto) > _MAX_TEXTO:
        return JSONResponse({"erro": f"Texto longo demais (máximo {_MAX_TEXTO} caracteres)."}, status_code=400)
    if not voz_id.strip():
        return JSONResponse({"erro": "Escolha uma voz cadastrada."}, status_code=400)
    try:
        if modelo not in {m["nome"] for m in _modelos_voz()}:
            return JSONResponse({"erro": "Modelo não disponível. Recarregue a página."}, status_code=400)
    except litellm.ErroLiteLLM as e:
        return JSONResponse({"erro": str(e)}, status_code=502)
    inicio = time.monotonic()
    try:
        audio = voz.gerar(texto, voz_id.strip(), modelo, formato)
    except voz.ErroVoz as e:
        return JSONResponse({"erro": str(e)}, status_code=e.status or 504)
    return Response(content=audio, media_type=voz.FORMATOS[formato], headers={
        "X-Tempo-Ms": str(round((time.monotonic() - inicio) * 1000)),
        "Content-Disposition": f'attachment; filename="voz-{time.strftime("%Y%m%d-%H%M%S")}.{formato}"',
    })
