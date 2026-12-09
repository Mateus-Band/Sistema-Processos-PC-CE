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

  // 2. Abas Unitário vs Lote na Triagem
  function iniciarAbas() {
    var botoes = document.querySelectorAll(".tab-btn[data-tab-target]");
    if (!botoes.length) return;
    botoes.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var alvo = btn.getAttribute("data-tab-target");
        botoes.forEach(function (b) {
          b.classList.toggle("active", b === btn);
        });
        document.querySelectorAll(".tab-panel").forEach(function (panel) {
          panel.style.display = panel.id === alvo ? "block" : "none";
        });
      });
    });
  }

  // 3. Mostrar/ocultar campo de texto quando etiqueta "Outros" for marcada
  function iniciarTagPickers() {
    document.querySelectorAll(".tag-picker[data-outros-target]").forEach(function (picker) {
      var targetId = picker.getAttribute("data-outros-target");
      var wrap = targetId ? document.getElementById(targetId) : null;
      if (!wrap) return;

      function atualizar() {
        var marcouOutros = false;
        picker.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
          var nome = (cb.getAttribute("data-nome") || "").trim().toLowerCase();
          if (cb.checked && nome === "outros") {
            marcouOutros = true;
          }
        });
        wrap.style.display = marcouOutros ? "block" : "none";
      }

      picker.addEventListener("change", atualizar);
      atualizar();
    });
  }

  // 4. Drag-and-drop para upload em lote
  function iniciarDropzoneLote() {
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

  // 5. Preview instantâneo na Entrada Unitária (leitura PDF + blob local + retorno NUP + trecho)
  function iniciarPreviewUnitario() {
    var dropzone = document.getElementById("dropzone-unitario");
    var fileInput = document.getElementById("arquivo-unitario-input");
    var statusEl = document.getElementById("preview-status");
    var frameEl = document.getElementById("preview-pdf-frame");
    var csrfEl = document.getElementById("csrf-unitario");
    if (!fileInput || !csrfEl) return;

    var lastBlobUrl = null;
    var ultimoTrecho = "";
    var confirmarInput = document.getElementById("unit_confirmar_atualizacao");
    var btnSubmitUnit = document.getElementById("btn-unitario-submit");
    var formUnit = document.getElementById("form-unitario");
    var retornoBox = document.getElementById("preview-retorno-alerta");
    var retornoTitulo = document.getElementById("preview-retorno-titulo");
    var retornoDesc = document.getElementById("preview-retorno-desc");
    var btnSim = document.getElementById("btn-unitario-sim");
    var btnCancelar = document.getElementById("btn-unitario-cancelar");
    var btnDevolver = document.getElementById("btn-unitario-devolver");

    var btnTrechoUnit = document.getElementById("btn-usar-trecho-unit");
    var resumoUnit = document.getElementById("unit_resumo");
    if (btnTrechoUnit && resumoUnit) {
      btnTrechoUnit.addEventListener("click", function () {
        if (ultimoTrecho) {
          resumoUnit.value = ultimoTrecho;
          resumoUnit.focus();
        }
      });
    }

    function resetarUnitario() {
      if (lastBlobUrl) {
        URL.revokeObjectURL(lastBlobUrl);
        lastBlobUrl = null;
      }
      if (formUnit) formUnit.reset();
      if (confirmarInput) confirmarInput.value = "0";
      if (frameEl) {
        frameEl.src = "";
        frameEl.style.display = "none";
      }
      if (statusEl) statusEl.textContent = "Operação cancelada.";
      if (retornoBox) retornoBox.style.display = "none";
      if (btnTrechoUnit) btnTrechoUnit.style.display = "none";
      if (btnSubmitUnit) {
        btnSubmitUnit.disabled = false;
        btnSubmitUnit.textContent = "Catalogar PDF (e Distribuir se selecionado)";
      }
    }

    if (btnCancelar) {
      btnCancelar.addEventListener("click", resetarUnitario);
    }

    async function processarArquivo(file) {
      if (!file) return;
      if (lastBlobUrl) {
        URL.revokeObjectURL(lastBlobUrl);
      }
      if (confirmarInput) confirmarInput.value = "0";
      if (btnSubmitUnit) {
        btnSubmitUnit.disabled = false;
        btnSubmitUnit.textContent = "Catalogar PDF (e Distribuir se selecionado)";
      }
      lastBlobUrl = URL.createObjectURL(file);
      if (frameEl) {
        frameEl.src = lastBlobUrl;
        frameEl.style.display = "block";
      }
      if (statusEl) {
        statusEl.textContent = "Lendo capa e texto do PDF...";
      }

      var fd = new FormData();
      fd.append("arquivo", file);
      try {
        var resp = await fetch("/api/triagem/preview", {
          method: "POST",
          headers: { "X-CSRF-Token": csrfEl.value },
          body: fd
        });
        var data = await resp.json();
        if (!resp.ok) {
          if (statusEl) statusEl.textContent = data.erro || "Falha ao ler PDF.";
          return;
        }
        if (statusEl) {
          statusEl.textContent = "PDF lido (" + data.num_paginas + " pág." + (data.usou_ocr ? " via OCR" : "") + ").";
        }
        var nupEl = document.getElementById("unit_nup");
        var assuntoEl = document.getElementById("unit_assunto_suite");
        var prioEl = document.getElementById("unit_prioridade");
        var prazoEl = document.getElementById("unit_prazo");
        var selectResp = document.getElementById("responsavel_id_upload");

        if (nupEl) nupEl.value = data.nup || "";
        if (assuntoEl) assuntoEl.value = data.assunto || "";
        if (prioEl && data.prioridade_sugerida) prioEl.value = data.prioridade_sugerida;
        if (prazoEl) {
          prazoEl.value = data.prazo_sugerido || data.prazo_existente || "";
        }

        ultimoTrecho = data.trecho_sugerido || "";
        if (btnTrechoUnit) {
          btnTrechoUnit.style.display = ultimoTrecho ? "inline-flex" : "none";
        }

        if (data.ja_catalogado && retornoBox) {
          retornoBox.style.display = "flex";
          if (retornoTitulo) {
            retornoTitulo.textContent = "Processo " + data.nup + " já catalogado, deseja atualizar as informações?";
          }
          if (retornoDesc) {
            retornoDesc.textContent = "Status: " + (data.status_atual_label || data.status_atual) +
              " • Responsável: " + (data.responsavel_atual_nome || "Fila de triagem") +
              " • Versão atual: v" + data.versao_atual;
          }
          if (btnSubmitUnit) {
            btnSubmitUnit.disabled = true;
            btnSubmitUnit.textContent = "Confirme Sim ou Cancelar acima";
          }
          if (btnSim) {
            btnSim.style.display = "inline-flex";
            btnSim.onclick = function () {
              if (confirmarInput) confirmarInput.value = "1";
              if (resumoUnit && !resumoUnit.value && data.resumo_existente) {
                resumoUnit.value = data.resumo_existente;
              }
              if (btnSubmitUnit) {
                btnSubmitUnit.disabled = false;
                btnSubmitUnit.textContent = "Confirmar Atualização do PDF";
              }
              if (retornoDesc) {
                retornoDesc.textContent = "Atualização confirmada. Revise os campos e clique em 'Confirmar Atualização do PDF'.";
              }
            };
          }
          if (btnDevolver && selectResp && data.ultimo_responsavel_id) {
            btnDevolver.style.display = "inline-flex";
            btnDevolver.textContent = "Selecionar " + data.ultimo_responsavel_nome;
            btnDevolver.onclick = function () {
              selectResp.value = String(data.ultimo_responsavel_id);
            };
          } else if (btnDevolver) {
            btnDevolver.style.display = "none";
          }
        } else if (retornoBox) {
          retornoBox.style.display = "none";
        }
      } catch (_err) {
        if (statusEl) statusEl.textContent = "Não foi possível pré-visualizar metadados; o envio completo ainda funcionará.";
      }
    }

    fileInput.addEventListener("change", function () {
      if (fileInput.files && fileInput.files[0]) {
        processarArquivo(fileInput.files[0]);
      }
    });

    if (dropzone) {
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
          processarArquivo(fileInput.files[0]);
        }
      });
    }
  }

  // 6. Controles da fila de distribuição, prazos rápidos e uso de trecho sugerido
  function iniciarControlesTriagem() {
    var selectAnalista = document.getElementById("responsavel_id_dist");
    var linhas = document.querySelectorAll("tr[data-analista-id]");

    function destacarLinhaAnalista(id) {
      linhas.forEach(function (tr) {
        tr.classList.toggle("selecionado", tr.getAttribute("data-analista-id") === String(id));
      });
    }

    linhas.forEach(function (tr) {
      tr.addEventListener("click", function () {
        var id = tr.getAttribute("data-analista-id");
        if (selectAnalista && id) {
          selectAnalista.value = id;
          destacarLinhaAnalista(id);
        }
      });
    });

    if (selectAnalista) {
      selectAnalista.addEventListener("change", function () {
        destacarLinhaAnalista(selectAnalista.value);
      });
    }

    document.querySelectorAll("button[data-sugerir-target]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var targetId = btn.getAttribute("data-sugerir-target");
        var sugerido = btn.getAttribute("data-sugerido-id");
        var sel = targetId ? document.getElementById(targetId) : null;
        if (sel && sugerido) {
          sel.value = sugerido;
          if (sel === selectAnalista) {
            destacarLinhaAnalista(sugerido);
          }
        }
      });
    });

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

    var btnTrechoDist = document.getElementById("btn-usar-trecho-dist");
    var resumoDist = document.getElementById("resumo_dist");
    if (btnTrechoDist && resumoDist) {
      btnTrechoDist.addEventListener("click", function () {
        var trecho = btnTrechoDist.getAttribute("data-trecho");
        if (trecho) {
          resumoDist.value = trecho;
          resumoDist.focus();
        }
      });
    }

    document.querySelectorAll("button[data-prazo-dias]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var targetId = btn.getAttribute("data-prazo-target") || "prazo_dist";
        var inputPrazo = document.getElementById(targetId);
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

  // 7. Botão Copiar NUP (com fallback compatível com HTTP em LAN)
  function iniciarCopiarNup() {
    document.addEventListener("click", function (e) {
      var btn = e.target && e.target.closest ? e.target.closest(".btn-copy-nup") : null;
      if (!btn) return;
      e.preventDefault();
      e.stopPropagation();
      var nup = btn.getAttribute("data-nup") || "";
      if (!nup) return;

      function marcarCopiado() {
        var antigo = btn.textContent;
        btn.textContent = "Copiado!";
        setTimeout(function () {
          btn.textContent = antigo;
        }, 1200);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(nup).then(marcarCopiado).catch(function () {
          copiarFallback(nup, marcarCopiado);
        });
      } else {
        copiarFallback(nup, marcarCopiado);
      }
    });
  }

  function copiarFallback(texto, onOk) {
    var ta = document.createElement("textarea");
    ta.value = texto;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
      if (document.execCommand("copy")) onOk();
    } catch (_err) {
      // Ignora erro de permissão
    }
    document.body.removeChild(ta);
  }

  // 8. Busca Global Rápida (Ctrl+K ou /)
  function iniciarBuscaRapida() {
    var modal = document.getElementById("quick-search-modal");
    var btnAbrir = document.getElementById("btn-abrir-busca");
    var btnFechar = document.getElementById("btn-fechar-busca");
    var input = document.getElementById("qs-input");
    var resultsEl = document.getElementById("qs-results");
    var linkTodos = document.getElementById("qs-ver-todos");
    if (!modal || !input || !resultsEl) return;

    var timer = null;

    function abrir() {
      modal.style.display = "flex";
      input.focus();
      input.select();
    }

    function fechar() {
      modal.style.display = "none";
    }

    if (btnAbrir) btnAbrir.addEventListener("click", abrir);
    if (btnFechar) btnFechar.addEventListener("click", fechar);
    modal.addEventListener("click", function (e) {
      if (e.target === modal) fechar();
    });

    document.addEventListener("keydown", function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (modal.style.display === "none") abrir();
        else fechar();
        return;
      }
      if (e.key === "Escape" && modal.style.display !== "none") {
        fechar();
        return;
      }
      if (e.key === "/" && modal.style.display === "none") {
        var tag = (document.activeElement && document.activeElement.tagName || "").toUpperCase();
        if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
          e.preventDefault();
          abrir();
        }
      }
    });

    function renderResultados(itens, q) {
      resultsEl.innerHTML = "";
      if (linkTodos) {
        linkTodos.href = q ? "/catalogo?q=" + encodeURIComponent(q) : "/catalogo";
      }
      if (!q || q.length < 2) {
        var p = document.createElement("p");
        p.className = "muted text-sm";
        p.textContent = "Digite pelo menos 2 caracteres para pesquisar em todo o catálogo acessível.";
        resultsEl.appendChild(p);
        return;
      }
      if (!itens || itens.length === 0) {
        var vazio = document.createElement("p");
        vazio.className = "muted text-sm";
        vazio.textContent = "Nenhum processo encontrado para \"" + q + "\".";
        resultsEl.appendChild(vazio);
        return;
      }
      itens.forEach(function (it) {
        var a = document.createElement("a");
        a.className = "qs-item";
        a.href = "/processos/" + it.id;

        var top = document.createElement("div");
        top.className = "btn-row";
        var code = document.createElement("span");
        code.className = "nup-code";
        code.textContent = it.nup;
        top.appendChild(code);

        var st = document.createElement("span");
        st.className = "badge badge-info";
        st.textContent = it.status_label;
        top.appendChild(st);

        if (it.prioridade === "URGENTE") {
          var urg = document.createElement("span");
          urg.className = "badge badge-urgente";
          urg.textContent = "URGENTE";
          top.appendChild(urg);
        }
        a.appendChild(top);

        var tit = document.createElement("div");
        tit.style.marginTop = "4px";
        var strong = document.createElement("strong");
        strong.textContent = it.titulo;
        tit.appendChild(strong);
        a.appendChild(tit);

        if (it.snippet_html) {
          var snip = document.createElement("div");
          snip.className = "search-snippet";
          var campoBadge = document.createElement("span");
          campoBadge.className = "badge badge-normal";
          campoBadge.style.marginRight = "6px";
          campoBadge.textContent = it.match_campo || "Trecho";
          snip.appendChild(campoBadge);
          var spanHtml = document.createElement("span");
          spanHtml.innerHTML = it.snippet_html; // HTML já escapado no backend
          snip.appendChild(spanHtml);
          a.appendChild(snip);
        }

        var meta = document.createElement("div");
        meta.className = "muted text-sm";
        meta.textContent = "Responsável: " + it.responsavel_nome + (it.prazo_br && it.prazo_br !== "—" ? " • Prazo: " + it.prazo_br : "");
        a.appendChild(meta);

        resultsEl.appendChild(a);
      });
    }

    input.addEventListener("input", function () {
      var q = input.value.trim();
      clearTimeout(timer);
      if (q.length < 2) {
        renderResultados([], q);
        return;
      }
      timer = setTimeout(async function () {
        try {
          var resp = await fetch("/api/busca-rapida?q=" + encodeURIComponent(q));
          if (!resp.ok) return;
          var data = await resp.json();
          renderResultados(data.resultados || [], q);
        } catch (_err) {
          // Ignora falha transitória
        }
      }, 180);
    });
  }

  // 9. Atalhos de catálogo e Ctrl+Enter na triagem
  function iniciarAtalhosExtras() {
    var formCat = document.getElementById("form-catalogo");
    if (formCat) {
      formCat.querySelectorAll(".auto-submit-cat").forEach(function (el) {
        el.addEventListener("change", function () {
          formCat.submit();
        });
      });
    }

    var formDist = document.getElementById("form-distribuir");
    if (formDist) {
      formDist.addEventListener("keydown", function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
          e.preventDefault();
          if (formDist.requestSubmit) formDist.requestSubmit();
          else formDist.submit();
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    iniciarSSE();
    iniciarAbas();
    iniciarTagPickers();
    iniciarDropzoneLote();
    iniciarPreviewUnitario();
    iniciarControlesTriagem();
    iniciarCopiarNup();
    iniciarBuscaRapida();
    iniciarAtalhosExtras();
  });
})();
