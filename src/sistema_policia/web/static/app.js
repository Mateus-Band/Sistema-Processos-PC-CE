(function () {
  "use strict";

  // 1. Conexão SSE para notificações em tempo real na LAN
  function iniciarSSE() {
    var bellCount = document.getElementById("notif-badge");
    if (!bellCount || typeof EventSource === "undefined") {
      return;
    }
    var es = new EventSource("/api/notificacoes/stream");
    es.addEventListener("notificacao", function (evt) {
      try {
        var payload = JSON.parse(evt.data);
        if (typeof payload.nao_lidas === "number") {
          bellCount.textContent = String(payload.nao_lidas);
          if (payload.nao_lidas > 0) {
            bellCount.classList.remove("zero");
          }
        }
        mostrarToast(payload);
      } catch (_err) {
        // Ignora evento malformado
      }
    });
  }

  function mostrarToast(payload) {
    var container = document.getElementById("toast-container");
    if (!container) return;
    var el = document.createElement("div");
    el.className = "toast" + (payload.prioridade === "URGENTE" ? " urgente" : "");
    var strong = document.createElement("strong");
    strong.textContent = payload.titulo || "Nova notificação";
    var body = document.createElement("div");
    body.textContent = payload.mensagem || "";
    el.appendChild(strong);
    el.appendChild(body);
    if (payload.processo_id) {
      var link = document.createElement("a");
      link.href = "/processos/" + payload.processo_id;
      link.textContent = "Abrir processo";
      link.style.color = "#93c5fd";
      link.style.display = "inline-block";
      link.style.marginTop = "4px";
      el.appendChild(link);
    }
    container.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 8000);
  }

  // 2. Drag-and-drop para upload em lote na triagem
  function iniciarDropzone() {
    var dropzone = document.getElementById("pdf-dropzone");
    var fileInput = document.getElementById("arquivos-input");
    var fileList = document.getElementById("arquivos-lista");
    if (!dropzone || !fileInput) return;

    function atualizarLista(files) {
      if (!fileList) return;
      if (!files || files.length === 0) {
        fileList.textContent = "";
        return;
      }
      fileList.textContent = files.length + " arquivo(s) selecionado(s): " +
        Array.from(files).slice(0, 5).map(function (f) { return f.name; }).join(", ") +
        (files.length > 5 ? " ..." : "");
    }

    fileInput.addEventListener("change", function () {
      atualizarLista(fileInput.files);
    });

    ["dragenter", "dragover"].forEach(function (evName) {
      dropzone.addEventListener(evName, function (e) {
        e.preventDefault();
        dropzone.classList.add("dragover");
      });
    });

    ["dragleave", "drop"].forEach(function (evName) {
      dropzone.addEventListener(evName, function (e) {
        e.preventDefault();
        dropzone.classList.remove("dragover");
      });
    });

    dropzone.addEventListener("drop", function (e) {
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        fileInput.files = e.dataTransfer.files;
        atualizarLista(fileInput.files);
      }
    });
  }

  // 3. Seleção de analista na tabela de carga + atalhos de prazo + sugestão de menor carga
  function iniciarControlesTriagem() {
    var selectAnalista = document.getElementById("responsavel_id_dist");
    var linhas = document.querySelectorAll("tr[data-analista-id]");
    linhas.forEach(function (tr) {
      tr.addEventListener("click", function () {
        var id = tr.getAttribute("data-analista-id");
        if (selectAnalista && id) {
          selectAnalista.value = id;
          destacarLinhaAnalista(id);
        }
      });
    });

    function destacarLinhaAnalista(id) {
      linhas.forEach(function (tr) {
        tr.classList.toggle("selecionado", tr.getAttribute("data-analista-id") === String(id));
      });
    }

    if (selectAnalista) {
      selectAnalista.addEventListener("change", function () {
        destacarLinhaAnalista(selectAnalista.value);
      });
    }

    var btnSugerir = document.getElementById("btn-sugerir-carga");
    if (btnSugerir && selectAnalista) {
      btnSugerir.addEventListener("click", function () {
        var sugerido = btnSugerir.getAttribute("data-sugerido-id");
        if (sugerido) {
          selectAnalista.value = sugerido;
          destacarLinhaAnalista(sugerido);
        }
      });
    }

    var btnRetorno = document.getElementById("btn-devolver-retorno");
    if (btnRetorno && selectAnalista) {
      btnRetorno.addEventListener("click", function () {
        var ult = btnRetorno.getAttribute("data-ultimo-id");
        if (ult) {
          selectAnalista.value = ult;
          destacarLinhaAnalista(ult);
        }
      });
    }

    var inputPrazo = document.getElementById("prazo_dist");
    document.querySelectorAll("button[data-prazo-dias]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (!inputPrazo) return;
        var dias = parseInt(btn.getAttribute("data-prazo-dias") || "0", 10);
        var dt = new Date();
        dt.setDate(dt.getDate() + dias);
        var yyyy = dt.getFullYear();
        var mm = String(dt.getMonth() + 1).padStart(2, "0");
        var dd = String(dt.getDate()).padStart(2, "0");
        inputPrazo.value = yyyy + "-" + mm + "-" + dd;
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    iniciarSSE();
    iniciarDropzone();
    iniciarControlesTriagem();
  });
})();
