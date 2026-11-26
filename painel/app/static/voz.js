// Voz: gera o áudio em /voz/gerar (POST com csrf no corpo), toca num <audio> e oferece download.
// A primeira geração inclui a carga do modelo na memória: a tela mostra o tempo decorrido e avisa.
(() => {
  const segundos = (ms) => `${(ms / 1000).toFixed(1).replace(".", ",")} s`;

  // Cadastro: mostra a duração da amostra escolhida (orientação; o servidor aceita de 3 a 30 s).
  const cadastro = document.querySelector("[data-voz-cadastro]");
  if (cadastro) {
    const arquivo = cadastro.querySelector("[data-amostra]");
    const aviso = cadastro.querySelector("[data-duracao]");
    arquivo.addEventListener("change", () => {
      aviso.textContent = "";
      const f = arquivo.files[0];
      if (!f) return;
      const url = URL.createObjectURL(f);
      const a = new Audio();
      a.preload = "metadata";
      a.addEventListener("loadedmetadata", () => {
        const d = a.duration;
        URL.revokeObjectURL(url);
        if (!isFinite(d)) return;
        const fora = d < 10 || d > 20;
        aviso.textContent = `Amostra: ${d.toFixed(1).replace(".", ",")} s${fora ? " (recomendado: 10 a 20 s)" : ""}.`;
        aviso.className = fora ? "aviso-texto" : "";
      });
      a.src = url;
    });
  }

  const raiz = document.querySelector("[data-voz]");
  const form = raiz && raiz.querySelector("[data-voz-form]");
  if (!form) return;
  const $ = (s) => form.querySelector(s);
  const botao = $("[data-gerar]");
  const progresso = $("[data-progresso]");
  const caixaErro = $("[data-erro]");
  const resultado = $("[data-resultado]");
  const player = $("[data-player]");
  const download = $("[data-download]");
  const metricas = $("[data-metricas]");
  const selo = $("[data-estado]");
  const contador = $("[data-contador]");
  const texto = form.elements.texto;
  let urlAtual = null;
  let carregado = {};

  texto.addEventListener("input", () => (contador.textContent = texto.value.length));

  const atualizarSelo = () => {
    const sim = !!carregado[form.elements.modelo.value];
    selo.textContent = sim ? "carregado" : "fora da memória";
    selo.className = `selo ${sim ? "ativo" : "neutro"}`;
    selo.title = sim ? "Na memória: a geração começa rápido."
      : "A primeira geração inclui a carga do modelo (~35 s; mais se precisar baixar os pesos).";
  };
  const atualizarEstado = async () => {
    try {
      const r = await fetch("/voz/estado.json", { credentials: "same-origin" });
      if (r.ok) carregado = await r.json();
    } catch (_) { /* selo fica como estava */ }
    atualizarSelo();
  };
  form.elements.modelo.addEventListener("change", atualizarSelo);
  atualizarEstado();

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    caixaErro.hidden = true;
    botao.disabled = true;
    const frio = !carregado[form.elements.modelo.value];
    const inicio = performance.now();
    const fase = frio ? "Carregando o modelo e gerando (a primeira chamada demora)…" : "Gerando…";
    progresso.textContent = fase;
    const relogio = setInterval(() => {
      progresso.textContent = `${fase} ${Math.round((performance.now() - inicio) / 1000)} s`;
    }, 1000);
    try {
      const corpo = new URLSearchParams(new FormData(form));
      const r = await fetch("/voz/gerar", { method: "POST", body: corpo, credentials: "same-origin" });
      if (!r.ok) {
        let msg = `Falha ao gerar (HTTP ${r.status}).`;
        try { msg = (await r.json()).erro || msg; } catch (_) { /* corpo não é JSON */ }
        throw new Error(msg);
      }
      const blob = await r.blob();
      if (urlAtual) URL.revokeObjectURL(urlAtual);
      urlAtual = URL.createObjectURL(blob);
      player.src = urlAtual;
      download.href = urlAtual;
      const nome = (r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/);
      download.download = nome ? nome[1] : `voz.${form.elements.formato.value}`;
      resultado.hidden = false;
      const total = performance.now() - inicio;
      player.addEventListener("loadedmetadata", () => {
        const d = player.duration;
        metricas.textContent = isFinite(d)
          ? `${segundos(total)} para ${d.toFixed(1).replace(".", ",")} s de áudio (RTF ${(total / 1000 / d).toFixed(2).replace(".", ",")})${frio ? " · incluiu a carga do modelo" : ""}`
          : `${segundos(total)}`;
      }, { once: true });
      progresso.textContent = "Pronto.";
    } catch (e) {
      caixaErro.textContent = e.message || "Falha ao gerar.";
      caixaErro.hidden = false;
      progresso.textContent = "";
    } finally {
      clearInterval(relogio);
      botao.disabled = false;
      atualizarEstado();
    }
  });
})();
