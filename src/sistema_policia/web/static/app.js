(function () {
  "use strict";

  var CSRF_GLOBAL = (document.body && document.body.getAttribute("data-csrf")) || "";
  var alertaController = null;
  var sharedAudioCtx = null;
  var somPendenteNivel = null;

  function isoParaBr(val) {
    if (!val) return "";
    var s = String(val).trim().slice(0, 10);
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    return m ? (m[3] + "/" + m[2] + "/" + m[1]) : s;
  }

  function brParaIso(val) {
    if (!val) return "";
    var s = String(val).trim().slice(0, 10);
    var m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(s);
    return m ? (m[3] + "-" + m[2] + "-" + m[1]) : "";
  }

  // 1. Conexão SSE para notificações em tempo real na LAN
  function iniciarSSE() {
    var bellCount = document.getElementById("notif-badge");
    if (!bellCount || typeof EventSource === "undefined") {
      return;
    }
    var es = new EventSource("/api/notificacoes/stream");

    function atualizarBadge(payload) {
      if (typeof payload.nao_lidas === "number") {
        bellCount.textContent = String(payload.nao_lidas);
        if (payload.nao_lidas > 0) {
          bellCount.classList.remove("zero");
        }
      }
    }

    es.addEventListener("notificacao", function (evt) {
      try {
        var payload = JSON.parse(evt.data);
        atualizarBadge(payload);
        mostrarToast(payload);
      } catch (_err) {
        // Ignora evento malformado
      }
    });

    es.addEventListener("alerta_prazo", function (evt) {
      try {
        var payload = JSON.parse(evt.data);
        atualizarBadge(payload);
        mostrarToast(payload);
        if (alertaController) {
          alertaController.recarregar(true, true);
        }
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
      link.style.color = "#f5e2b8";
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
    var ultimoAssunto = "";
    var ultimoInteressado = "";
    var ultimoNup = "";
    var unitSemTimer = null;
    var resumoAutoPreenchido = false;
    var confirmarInput = document.getElementById("unit_confirmar_atualizacao");
    var btnSubmitUnit = document.getElementById("btn-unitario-submit");
    var formUnit = document.getElementById("form-unitario");
    var retornoBox = document.getElementById("preview-retorno-alerta");
    var retornoTitulo = document.getElementById("preview-retorno-titulo");
    var retornoDesc = document.getElementById("preview-retorno-desc");
    var btnSim = document.getElementById("btn-unitario-sim");
    var btnCancelar = document.getElementById("btn-unitario-cancelar");
    var btnLimpar = document.getElementById("btn-unitario-limpar");
    var btnDevolver = document.getElementById("btn-unitario-devolver");
    var unitSemBox = document.getElementById("unit-semelhantes-box");
    var unitRelInputs = document.getElementById("unit-relacionados-inputs");

    var btnTrechoUnit = document.getElementById("btn-usar-trecho-unit");
    var resumoUnit = document.getElementById("unit_resumo");
    if (btnTrechoUnit && resumoUnit) {
      btnTrechoUnit.addEventListener("click", function () {
        if (ultimoTrecho) {
          resumoUnit.value = ultimoTrecho;
          resumoAutoPreenchido = false;
          resumoUnit.focus();
          resumoUnit.dispatchEvent(new Event("input"));
        }
      });
    }

    if (resumoUnit) {
      resumoUnit.addEventListener("input", function (evt) {
        if (evt && evt.isTrusted) {
          resumoAutoPreenchido = false;
        }
        if (!unitSemBox) return;
        clearTimeout(unitSemTimer);
        var txt = resumoUnit.value.trim();
        if (txt.length < 3 && !ultimoAssunto && !ultimoInteressado) {
          return;
        }
        unitSemTimer = setTimeout(function () {
          buscarERenderizarSemelhantes({
            q: txt,
            assunto: ultimoAssunto,
            interessado: ultimoInteressado,
            excluirNup: ultimoNup,
            boxEl: unitSemBox,
            selectTargetId: "responsavel_id_upload",
            inputsTargetId: "unit-relacionados-inputs"
          });
        }, 280);
      });
    }

    function resetarUnitario() {
      if (lastBlobUrl) {
        URL.revokeObjectURL(lastBlobUrl);
        lastBlobUrl = null;
      }
      ultimoTrecho = "";
      ultimoAssunto = "";
      ultimoInteressado = "";
      ultimoNup = "";
      resumoAutoPreenchido = false;
      if (formUnit) formUnit.reset();
      if (resumoUnit) resumoUnit.value = "";
      if (confirmarInput) confirmarInput.value = "0";
      if (unitRelInputs) unitRelInputs.innerHTML = "";
      if (unitSemBox) {
        unitSemBox.innerHTML = "";
        unitSemBox.style.display = "none";
      }
      if (frameEl) {
        frameEl.src = "";
        frameEl.style.display = "none";
      }
      if (statusEl) statusEl.textContent = "Operação cancelada.";
      if (retornoBox) retornoBox.style.display = "none";
      if (btnTrechoUnit) btnTrechoUnit.style.display = "none";
      var hcUnit = document.getElementById("unit_eh_hc");
      var hcHint = document.getElementById("unit-hc-detected-hint");
      if (hcUnit) hcUnit.checked = false;
      if (hcHint) hcHint.style.display = "none";
      var origemSetorEl = document.getElementById("unit_origem_setor_id");
      if (origemSetorEl) origemSetorEl.value = "";
      var tagPickerReset = document.querySelector("#form-unitario .tag-picker");
      if (tagPickerReset) {
        tagPickerReset.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
          cb.checked = false;
        });
        tagPickerReset.dispatchEvent(new Event("change"));
      }
      var segUnitReset = document.querySelector("#form-unitario .segmented-toggle");
      document.querySelectorAll('#form-unitario input[name="origem_tipo"]').forEach(function (rb) {
        rb.checked = false;
      });
      sincronizarSegmentedGroup(segUnitReset);
      if (btnSubmitUnit) {
        btnSubmitUnit.disabled = false;
        btnSubmitUnit.textContent = "Catalogar Processo";
      }
    }

    if (btnCancelar) {
      btnCancelar.addEventListener("click", resetarUnitario);
    }
    if (btnLimpar) {
      btnLimpar.addEventListener("click", resetarUnitario);
    }

    async function processarArquivo(file) {
      if (!file) return;
      if (lastBlobUrl) {
        URL.revokeObjectURL(lastBlobUrl);
      }
      if (confirmarInput) confirmarInput.value = "0";
      if (btnSubmitUnit) {
        btnSubmitUnit.disabled = false;
        btnSubmitUnit.textContent = "Catalogar Processo";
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
        var nupEl = document.getElementById("unit_nup");
        var assuntoEl = document.getElementById("unit_assunto_suite");
        var prioEl = document.getElementById("unit_prioridade");
        var hcEl = document.getElementById("unit_eh_hc");
        var hcHintEl = document.getElementById("unit-hc-detected-hint");
        var prazoEl = document.getElementById("unit_prazo");
        var selectResp = document.getElementById("responsavel_id_upload");

        if (nupEl) nupEl.value = data.nup || "";
        if (assuntoEl) assuntoEl.value = data.assunto || "";
        var ehHc = Boolean(data.eh_hc || data.eh_hc_existente);
        if (hcEl) hcEl.checked = ehHc;
        if (hcHintEl) hcHintEl.style.display = data.eh_hc ? "inline-block" : "none";
        if (prioEl) {
          if (ehHc) {
            prioEl.value = "URGENTE";
          } else if (data.prioridade_sugerida) {
            prioEl.value = data.prioridade_sugerida;
          }
        }
        var origemEscolhida = data.origem_tipo_existente || data.origem_tipo_sugerido || "";
        var segUnitGroup = document.querySelector("#form-unitario .segmented-toggle");
        document.querySelectorAll('#form-unitario input[name="origem_tipo"]').forEach(function (rb) {
          rb.checked = Boolean(origemEscolhida && rb.value === origemEscolhida);
        });
        sincronizarSegmentedGroup(segUnitGroup);

        var setorOrigemEl = document.getElementById("unit_origem_setor_id");
        var setorSug = data.origem_setor_id_existente || data.origem_setor_id_sugerido || "";
        if (setorOrigemEl) {
          setorOrigemEl.value = setorSug ? String(setorSug) : "";
        }

        var tagsAlvo =
          data.etiqueta_ids_existentes && data.etiqueta_ids_existentes.length
            ? data.etiqueta_ids_existentes
            : data.etiqueta_ids_sugeridas || [];
        var tagSet = new Set(tagsAlvo.map(String));
        var tagPickerUnit = document.querySelector("#form-unitario .tag-picker");
        if (tagPickerUnit) {
          tagPickerUnit.querySelectorAll('input[type="checkbox"]').forEach(function (cb) {
            cb.checked = tagSet.has(String(cb.value));
          });
          tagPickerUnit.dispatchEvent(new Event("change"));
        }
        var unitOutrosEl = document.getElementById("unit_outros_texto");
        if (unitOutrosEl && data.etiqueta_outros_existente && !unitOutrosEl.value) {
          unitOutrosEl.value = data.etiqueta_outros_existente;
        }

        if (prazoEl) {
          var isoVal = data.prazo_sugerido || data.prazo_existente || "";
          prazoEl.value = isoParaBr(isoVal);
          var syncUnit = document.querySelector('.date-native-hidden[data-date-sync="unit_prazo"]');
          if (syncUnit) syncUnit.value = isoVal;
        }

        ultimoTrecho = data.trecho_sugerido || "";
        ultimoAssunto = data.assunto || "";
        ultimoInteressado = data.interessado || "";
        ultimoNup = data.nup || "";
        if (!data.ja_catalogado && data.trecho_sugerido && resumoUnit && (!resumoUnit.value.trim() || resumoAutoPreenchido)) {
          resumoUnit.value = data.trecho_sugerido;
          resumoAutoPreenchido = true;
        }
        if (btnTrechoUnit) {
          btnTrechoUnit.style.display = ultimoTrecho ? "inline-flex" : "none";
        }
        if (statusEl) {
          var detectados = [];
          if (data.eh_hc) detectados.push("HC");
          if (origemEscolhida) detectados.push("Demanda " + (origemEscolhida === "INTERNA" ? "Interna" : "Externa"));
          if (setorSug) detectados.push("Origem");
          if (tagsAlvo.length) detectados.push("Etiquetas");
          if (data.prazo_sugerido || data.prazo_existente) detectados.push("Prazo");
          if (!data.ja_catalogado && data.trecho_sugerido) detectados.push("Resumo");
          statusEl.textContent =
            "PDF lido (" +
            data.num_paginas +
            " pág." +
            (data.usou_ocr ? " via OCR" : "") +
            ")" +
            (detectados.length ? " • Detectado: " + detectados.join(", ") + " (edite se necessário)." : ".");
        }
        if (unitSemBox) {
          renderizarSemelhantes({
            itens: data.semelhantes || [],
            boxEl: unitSemBox,
            selectTargetId: "responsavel_id_upload",
            inputsTargetId: "unit-relacionados-inputs"
          });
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
        var iso = yyyy + "-" + mm + "-" + dd;
        if (inputPrazo.classList.contains("input-data-br") || inputPrazo.type !== "date") {
          inputPrazo.value = dd + "/" + mm + "/" + yyyy;
          var syncEl = document.querySelector('.date-native-hidden[data-date-sync="' + targetId + '"]');
          if (syncEl) syncEl.value = iso;
        } else {
          inputPrazo.value = iso;
        }
      });
    });

    // Vincula botões de processos semelhantes já renderizados na distribuição em lote
    var distSemBox = document.getElementById("dist-semelhantes-box");
    var resumoDistEl = document.getElementById("resumo_dist");
    if (distSemBox) {
      ligarAcoesSemelhantes(distSemBox);
      if (resumoDistEl) {
        var distTimer = null;
        resumoDistEl.addEventListener("input", function () {
          clearTimeout(distTimer);
          distTimer = setTimeout(function () {
            buscarERenderizarSemelhantes({
              q: resumoDistEl.value.trim(),
              assunto: distSemBox.getAttribute("data-assunto") || "",
              interessado: distSemBox.getAttribute("data-interessado") || "",
              excluirId: distSemBox.getAttribute("data-excluir-id") || "",
              excluirNup: distSemBox.getAttribute("data-excluir-nup") || "",
              boxEl: distSemBox,
              selectTargetId: "responsavel_id_dist",
              inputsTargetId: "dist-relacionados-inputs"
            });
          }, 280);
        });
      }
    }
  }

  function obterSetRelacionados(inputsTargetId) {
    var wrap = document.getElementById(inputsTargetId);
    var ids = new Set();
    if (!wrap) return ids;
    wrap.querySelectorAll('input[name="relacionado_ids"]').forEach(function (inp) {
      if (inp.value) ids.add(String(inp.value));
    });
    return ids;
  }

  function sincronizarInputsRelacionados(inputsTargetId, setIds) {
    var wrap = document.getElementById(inputsTargetId);
    if (!wrap) return;
    wrap.innerHTML = "";
    setIds.forEach(function (idVal) {
      var inp = document.createElement("input");
      inp.type = "hidden";
      inp.name = "relacionado_ids";
      inp.value = String(idVal);
      wrap.appendChild(inp);
    });
  }

  function ligarAcoesSemelhantes(container) {
    container.querySelectorAll(".btn-sem-resp").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var respId = btn.getAttribute("data-resp-id");
        var selId = btn.getAttribute("data-select-target");
        var sel = selId ? document.getElementById(selId) : null;
        if (sel && respId) {
          sel.value = String(respId);
          sel.dispatchEvent(new Event("change"));
        }
      });
    });

    container.querySelectorAll(".btn-sem-vincular").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var semId = String(btn.getAttribute("data-sem-id") || "");
        var inputsId = btn.getAttribute("data-inputs-target") || "";
        if (!semId || !inputsId) return;
        var selecionados = obterSetRelacionados(inputsId);
        var card = btn.closest(".similar-item");
        if (selecionados.has(semId)) {
          selecionados.delete(semId);
          btn.textContent = "Vincular como relacionado";
          if (card) card.classList.remove("vinculado");
        } else {
          selecionados.add(semId);
          btn.textContent = "Vinculado";
          if (card) card.classList.add("vinculado");
        }
        sincronizarInputsRelacionados(inputsId, selecionados);
      });
    });
  }

  function renderizarSemelhantes(opts) {
    var boxEl = opts.boxEl;
    var itens = opts.itens || [];
    var selectTargetId = opts.selectTargetId;
    var inputsTargetId = opts.inputsTargetId;
    if (!boxEl) return;

    boxEl.innerHTML = "";
    if (!itens.length) {
      boxEl.style.display = "none";
      return;
    }

    var selecionados = obterSetRelacionados(inputsTargetId);
    boxEl.style.display = "block";

    var titulo = document.createElement("h4");
    titulo.textContent = "Processos Semelhantes já Catalogados (" + itens.length + ")";
    boxEl.appendChild(titulo);

    var lista = document.createElement("div");
    lista.className = "similar-list";

    itens.forEach(function (sem) {
      var semIdStr = String(sem.id);
      var vinculado = selecionados.has(semIdStr);

      var card = document.createElement("div");
      card.className = "similar-item" + (vinculado ? " vinculado" : "");
      card.setAttribute("data-sem-id", semIdStr);

      var top = document.createElement("div");
      top.className = "page-header";
      top.style.marginBottom = "4px";

      var left = document.createElement("div");
      var link = document.createElement("a");
      link.href = "/processos/" + sem.id;
      link.target = "_blank";
      link.className = "nup-code";
      link.textContent = sem.nup;
      left.appendChild(link);

      var badgeSt = document.createElement("span");
      badgeSt.className = "badge badge-info";
      badgeSt.style.marginLeft = "6px";
      badgeSt.textContent = sem.status_label || sem.status;
      left.appendChild(badgeSt);
      top.appendChild(left);

      var acoes = document.createElement("div");
      acoes.className = "btn-row";

      if (sem.responsavel_id) {
        var btnResp = document.createElement("button");
        btnResp.type = "button";
        btnResp.className = "btn btn-secondary btn-sm btn-sem-resp";
        btnResp.setAttribute("data-resp-id", String(sem.responsavel_id));
        btnResp.setAttribute("data-select-target", selectTargetId);
        btnResp.textContent = "Usar mesmo responsável";
        acoes.appendChild(btnResp);
      }

      var btnVinc = document.createElement("button");
      btnVinc.type = "button";
      btnVinc.className = "btn btn-secondary btn-sm btn-sem-vincular";
      btnVinc.setAttribute("data-sem-id", semIdStr);
      btnVinc.setAttribute("data-inputs-target", inputsTargetId);
      btnVinc.textContent = vinculado ? "Vinculado" : "Vincular como relacionado";
      acoes.appendChild(btnVinc);

      top.appendChild(acoes);
      card.appendChild(top);

      var desc = document.createElement("div");
      desc.className = "text-sm";
      var strong = document.createElement("strong");
      strong.textContent = sem.titulo || sem.assunto || "";
      desc.appendChild(strong);
      card.appendChild(desc);

      var meta = document.createElement("div");
      meta.className = "muted text-sm";
      var textoMeta = "Resp.: " + (sem.responsavel_nome || "Aguardando distribuição");
      if (sem.termos_comuns && sem.termos_comuns.length) {
        textoMeta += " • Termos: " + sem.termos_comuns.join(", ");
      }
      meta.textContent = textoMeta;
      card.appendChild(meta);

      lista.appendChild(card);
    });

    boxEl.appendChild(lista);
    ligarAcoesSemelhantes(boxEl);
  }

  async function buscarERenderizarSemelhantes(opts) {
    try {
      var params = new URLSearchParams();
      if (opts.q) params.set("q", opts.q);
      if (opts.assunto) params.set("assunto", opts.assunto);
      if (opts.interessado) params.set("interessado", opts.interessado);
      if (opts.excluirId) params.set("excluir_id", opts.excluirId);
      if (opts.excluirNup) params.set("excluir_nup", opts.excluirNup);
      var resp = await fetch("/api/triagem/semelhantes?" + params.toString());
      if (!resp.ok) return;
      var data = await resp.json();
      renderizarSemelhantes({
        itens: data.semelhantes || [],
        boxEl: opts.boxEl,
        selectTargetId: opts.selectTargetId,
        inputsTargetId: opts.inputsTargetId
      });
    } catch (_err) {
      // Ignora erro transitório
    }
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
    var incConcEl = document.getElementById("qs-incluir-concluidos");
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
      var incConc = Boolean(incConcEl && incConcEl.checked);
      if (linkTodos) {
        var params = [];
        if (q) params.push("q=" + encodeURIComponent(q));
        if (incConc) params.push("incluir_concluidos=1");
        linkTodos.href = params.length ? "/catalogo?" + params.join("&") : "/catalogo";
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

        if (it.eh_hc) {
          var hcBadge = document.createElement("span");
          hcBadge.className = "badge badge-hc";
          hcBadge.textContent = "HC";
          top.appendChild(hcBadge);
        }

        if (it.prioridade === "URGENTE") {
          var urg = document.createElement("span");
          urg.className = "badge badge-urgente";
          urg.textContent = "URGENTE";
          top.appendChild(urg);
        }

        if (it.origem_tipo) {
          var dem = document.createElement("span");
          dem.className = "badge " + (it.origem_tipo === "INTERNA" ? "badge-demanda-interna" : "badge-demanda-externa");
          dem.textContent = it.origem_tipo === "INTERNA" ? "Interna" : "Externa";
          top.appendChild(dem);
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

    function dispararBuscaRapida() {
      var q = input.value.trim();
      clearTimeout(timer);
      if (q.length < 2) {
        renderResultados([], q);
        return;
      }
      var incConc = Boolean(incConcEl && incConcEl.checked);
      timer = setTimeout(async function () {
        try {
          var url = "/api/busca-rapida?q=" + encodeURIComponent(q) + (incConc ? "&incluir_concluidos=1" : "");
          var resp = await fetch(url);
          if (!resp.ok) return;
          var data = await resp.json();
          renderResultados(data.resultados || [], q);
        } catch (_err) {
          // Ignora falha transitória
        }
      }, 180);
    }

    input.addEventListener("input", dispararBuscaRapida);
    if (incConcEl) {
      incConcEl.addEventListener("change", dispararBuscaRapida);
    }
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

  // 10. Modal de Despacho para Outro Setor
  function iniciarModalDespacho() {
    var modal = document.getElementById("modal-despachar");
    var btnAbrir = document.getElementById("btn-abrir-despachar");
    var btnFechar = document.getElementById("btn-fechar-despachar");
    var btnCancelar = document.getElementById("btn-cancelar-despachar");
    if (!modal || !btnAbrir) return;

    function abrir() {
      modal.style.display = "flex";
      var sel = document.getElementById("despacho_setor_id");
      if (sel) sel.focus();
    }

    function fechar() {
      modal.style.display = "none";
    }

    btnAbrir.addEventListener("click", abrir);
    if (btnFechar) btnFechar.addEventListener("click", fechar);
    if (btnCancelar) btnCancelar.addEventListener("click", fechar);
    modal.addEventListener("click", function (e) {
      if (e.target === modal) fechar();
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && modal.style.display !== "none") {
        fechar();
      }
    });
  }

  // 11. Motor de Alertas Alarmantes (Web Audio local + popup + soneca com comentário)
  function obterAudioCtx() {
    var AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    if (!sharedAudioCtx || sharedAudioCtx.state === "closed") {
      sharedAudioCtx = new AudioCtx();
    }
    return sharedAudioCtx;
  }

  function emitirBipsNoCtx(ctx, nivel) {
    var freqs = nivel === "CRITICO" ? [880, 1046, 880] : [660, 784];
    var inicio = ctx.currentTime + 0.02;
    freqs.forEach(function (freq, idx) {
      var osc = ctx.createOscillator();
      var gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(freq, inicio + idx * 0.22);
      gain.gain.setValueAtTime(0.001, inicio + idx * 0.22);
      gain.gain.exponentialRampToValueAtTime(0.22, inicio + idx * 0.22 + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.001, inicio + idx * 0.22 + 0.18);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(inicio + idx * 0.22);
      osc.stop(inicio + idx * 0.22 + 0.19);
    });
  }

  function atualizarBotaoSomPendente(pendente) {
    var btnSom = document.getElementById("btn-alerta-som");
    if (!btnSom) return;
    btnSom.classList.toggle("btn-som-pendente", Boolean(pendente));
    btnSom.textContent = pendente ? "Som (clique para ativar)" : "Som";
  }

  function tocarSomAlerta(nivel) {
    try {
      var ctx = obterAudioCtx();
      if (!ctx) return;
      if (ctx.state === "running") {
        somPendenteNivel = null;
        atualizarBotaoSomPendente(false);
        emitirBipsNoCtx(ctx, nivel);
        return;
      }
      if (ctx.resume) {
        ctx.resume().then(function () {
          if (ctx.state === "running") {
            somPendenteNivel = null;
            atualizarBotaoSomPendente(false);
            emitirBipsNoCtx(ctx, nivel);
          } else {
            somPendenteNivel = nivel;
            atualizarBotaoSomPendente(true);
          }
        }).catch(function () {
          somPendenteNivel = nivel;
          atualizarBotaoSomPendente(true);
        });
      } else {
        somPendenteNivel = nivel;
        atualizarBotaoSomPendente(true);
      }
    } catch (_err) {
      // Silencioso caso navegador não suporte Web Audio
    }
  }

  function iniciarDesbloqueioAudio() {
    function tentarDesbloquear() {
      var ctx = obterAudioCtx();
      if (!ctx) return;
      if (ctx.state === "suspended" && ctx.resume) {
        ctx.resume().then(function () {
          if (ctx.state === "running" && somPendenteNivel) {
            var nivel = somPendenteNivel;
            var modal = document.getElementById("alerta-prazo-modal");
            somPendenteNivel = null;
            atualizarBotaoSomPendente(false);
            if (modal && modal.style.display !== "none") {
              emitirBipsNoCtx(ctx, nivel);
            }
          }
        }).catch(function () {});
      } else if (ctx.state === "running" && somPendenteNivel) {
        var nivelOk = somPendenteNivel;
        var modalOk = document.getElementById("alerta-prazo-modal");
        somPendenteNivel = null;
        atualizarBotaoSomPendente(false);
        if (modalOk && modalOk.style.display !== "none") {
          emitirBipsNoCtx(ctx, nivelOk);
        }
      }
    }
    document.addEventListener("pointerdown", tentarDesbloquear);
    document.addEventListener("keydown", tentarDesbloquear);
  }

  // 12. Máscara dd/mm/aaaa e calendário opcional
  function iniciarDatasBR() {
    document.querySelectorAll(".input-data-br").forEach(function (inp) {
      inp.addEventListener("input", function () {
        var dig = inp.value.replace(/\D/g, "").slice(0, 8);
        var fmt = dig;
        if (dig.length > 4) {
          fmt = dig.slice(0, 2) + "/" + dig.slice(2, 4) + "/" + dig.slice(4);
        } else if (dig.length > 2) {
          fmt = dig.slice(0, 2) + "/" + dig.slice(2);
        }
        inp.value = fmt;
        var sync = document.querySelector('.date-native-hidden[data-date-sync="' + inp.id + '"]');
        if (sync) {
          var iso = brParaIso(fmt);
          if (iso) sync.value = iso;
        }
      });
    });

    document.querySelectorAll(".btn-date-picker").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var alvoId = btn.getAttribute("data-date-for");
        if (!alvoId) return;
        var visivel = document.getElementById(alvoId);
        var hidden = document.querySelector('.date-native-hidden[data-date-sync="' + alvoId + '"]');
        if (!hidden) return;
        if (visivel) {
          var iso = brParaIso(visivel.value);
          if (iso) hidden.value = iso;
        }
        if (hidden.showPicker) {
          try {
            hidden.showPicker();
            return;
          } catch (_err) {
            // Fallback abaixo
          }
        }
        hidden.focus();
        hidden.click();
      });
    });

    document.querySelectorAll(".date-native-hidden").forEach(function (hidden) {
      hidden.addEventListener("change", function () {
        var alvoId = hidden.getAttribute("data-date-sync");
        var visivel = alvoId ? document.getElementById(alvoId) : null;
        if (visivel && hidden.value) {
          visivel.value = isoParaBr(hidden.value);
          visivel.dispatchEvent(new Event("input"));
        }
      });
    });
  }

  // 13. Confirmação em formulários destrutivos (compatível com CSP)
  function iniciarConfirmacoes() {
    document.addEventListener("submit", function (e) {
      var form = e.target;
      if (!form || !form.getAttribute) return;
      var msg = form.getAttribute("data-confirm");
      if (msg && !window.confirm(msg)) {
        e.preventDefault();
      }
    });
  }

  function iniciarAlertasPrazo() {
    var modal = document.getElementById("alerta-prazo-modal");
    if (!modal) return;

    var headerEl = document.getElementById("alerta-modal-header");
    var sevEl = document.getElementById("alerta-modal-sev");
    var contEl = document.getElementById("alerta-modal-cont");
    var tituloEl = document.getElementById("alerta-modal-titulo");
    var msgEl = document.getElementById("alerta-modal-msg");
    var resumoEl = document.getElementById("alerta-modal-resumo");
    var metaEl = document.getElementById("alerta-modal-meta");
    var linkEl = document.getElementById("alerta-modal-link");
    var comentEl = document.getElementById("alerta-comentario-input");
    var erroEl = document.getElementById("alerta-soneca-erro");
    var btnSom = document.getElementById("btn-alerta-som");
    var btnMin = document.getElementById("btn-alerta-minimizar");

    var fila = [];
    var indiceAtual = 0;

    function limparErro() {
      if (erroEl) {
        erroEl.textContent = "";
        erroEl.style.display = "none";
      }
    }

    function mostrarErro(txt) {
      if (erroEl) {
        erroEl.textContent = txt;
        erroEl.style.display = "block";
      }
    }

    function exibirModalAtual(tocarAudio) {
      if (!fila.length) {
        modal.style.display = "none";
        return;
      }
      if (indiceAtual >= fila.length) indiceAtual = 0;
      var al = fila[indiceAtual];
      if (headerEl) {
        headerEl.className = "alerta-modal-header " + (al.nivel === "AVISO" ? "aviso" : "critico");
      }
      if (sevEl) {
        sevEl.textContent = al.nivel === "CRITICO" ? "PRAZO CRÍTICO / URGENTE" : "ATENÇÃO AO PRAZO";
        sevEl.className = "badge " + (al.nivel === "AVISO" ? "badge-alta" : "badge-urgente");
      }
      if (contEl) contEl.textContent = "Alerta " + (indiceAtual + 1) + " de " + fila.length;
      if (tituloEl) tituloEl.textContent = al.titulo || ("Processo " + al.nup);
      if (msgEl) msgEl.textContent = al.mensagem || "";
      if (resumoEl) resumoEl.textContent = al.resumo || "";
      if (metaEl) {
        metaEl.textContent = "Responsável: " + (al.responsavel_nome || "—") +
          (al.setor_nome ? " • Setor: " + al.setor_nome : "");
      }
      if (linkEl) linkEl.href = "/processos/" + al.processo_id;
      if (comentEl) comentEl.value = "";
      limparErro();

      modal.style.display = "flex";
      if (tocarAudio) {
        tocarSomAlerta(al.nivel);
      }
    }

    async function recarregar(forcarAbertura, tocarAudio) {
      try {
        var resp = await fetch("/api/alertas/ativos");
        if (!resp.ok) return;
        var data = await resp.json();
        fila = data.alertas || [];
        indiceAtual = 0;
        if (!fila.length) {
          modal.style.display = "none";
          return;
        }
        var jaMinimizou = sessionStorage.getItem("pcce_alerta_min_" + (fila[0].chave || "")) === "1";
        if (forcarAbertura || !jaMinimizou) {
          exibirModalAtual(tocarAudio);
        }
      } catch (_err) {
        // Ignora erro transitório
      }
    }

    if (btnSom) {
      btnSom.addEventListener("click", function () {
        var al = fila[indiceAtual] || {};
        tocarSomAlerta(al.nivel || "CRITICO");
      });
    }

    if (btnMin) {
      btnMin.addEventListener("click", function () {
        var al = fila[indiceAtual];
        if (al && al.chave) {
          sessionStorage.setItem("pcce_alerta_min_" + al.chave, "1");
        }
        modal.style.display = "none";
      });
    }

    modal.querySelectorAll(".btn-alerta-soneca").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        var al = fila[indiceAtual];
        if (!al) return;
        var comentario = comentEl ? comentEl.value.trim() : "";
        if (comentario.length < 5) {
          mostrarErro("Escreva um comentário de atualização (mín. 5 caracteres) antes de adiar o alerta.");
          if (comentEl) comentEl.focus();
          return;
        }
        var opcao = btn.getAttribute("data-soneca") || "2h";
        limparErro();
        try {
          var resp = await fetch("/api/alertas/soneca", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": CSRF_GLOBAL
            },
            body: JSON.stringify({
              processo_id: al.processo_id,
              origem: al.origem,
              despacho_id: al.despacho_id,
              opcao_soneca: opcao,
              comentario: comentario
            })
          });
          var data = await resp.json();
          if (!resp.ok) {
            mostrarErro(data.erro || "Não foi possível registrar a soneca.");
            return;
          }
          fila.splice(indiceAtual, 1);
          mostrarToast({
            titulo: "Alerta adiado (" + (data.label || opcao) + ")",
            mensagem: "Comentário registrado no histórico de " + al.nup + ".",
            processo_id: al.processo_id
          });
          exibirModalAtual(false);
        } catch (_err) {
          mostrarErro("Falha de comunicação ao salvar o comentário.");
        }
      });
    });

    document.querySelectorAll(".btn-abrir-alerta-direto").forEach(function (btn) {
      btn.addEventListener("click", async function () {
        var idx = parseInt(btn.getAttribute("data-alerta-idx") || "0", 10);
        await recarregar(true, false);
        if (fila.length > 0) {
          indiceAtual = isNaN(idx) || idx >= fila.length ? 0 : idx;
          exibirModalAtual(true);
        }
      });
    });

    var btnTestarAlarme = document.getElementById("btn-testar-alarme");
    if (btnTestarAlarme) {
      btnTestarAlarme.addEventListener("click", function () {
        tocarSomAlerta("CRITICO");
      });
    }

    alertaController = { recarregar: recarregar };
    recarregar(false, true);
  }

  function sincronizarSegmentedGroup(container) {
    if (!container) return;
    container.querySelectorAll(".segmented-opt").forEach(function (opt) {
      var rb = opt.querySelector('input[type="radio"]');
      opt.classList.toggle("is-selected", Boolean(rb && rb.checked));
    });
  }

  function iniciarSegmentedToggles() {
    document.querySelectorAll(".segmented-toggle").forEach(function (group) {
      sincronizarSegmentedGroup(group);
      group.addEventListener("change", function () {
        sincronizarSegmentedGroup(group);
      });
    });
  }

  function iniciarControlesHC() {
    document.querySelectorAll("[data-hc-prio-target]").forEach(function (chk) {
      chk.addEventListener("change", function () {
        if (!chk.checked) return;
        var targetId = chk.getAttribute("data-hc-prio-target");
        var selectEl = targetId ? document.getElementById(targetId) : null;
        if (selectEl) {
          selectEl.value = "URGENTE";
        }
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    iniciarDesbloqueioAudio();
    iniciarDatasBR();
    iniciarConfirmacoes();
    iniciarSSE();
    iniciarAbas();
    iniciarTagPickers();
    iniciarSegmentedToggles();
    iniciarDropzoneLote();
    iniciarPreviewUnitario();
    iniciarControlesHC();
    iniciarControlesTriagem();
    iniciarCopiarNup();
    iniciarBuscaRapida();
    iniciarAtalhosExtras();
    iniciarModalDespacho();
    iniciarAlertasPrazo();
  });
})();
