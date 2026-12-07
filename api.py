# -*- coding: utf-8 -*-
import base64
import json
import logging
import re
import shutil
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).parent / "src"))

from cnpj_api import build_router as build_cnpj_router
from cnpj_service import CnpjService
from config import (COLUMN_MAP, FIELD_FILL_DEFAULTS, FIELD_RULES,
                    REQUIRED_FIELDS, TEMPLATE_COLUMNS, TEMPLATE_DEFAULTS)
from fiscal import (REGIMES, ResultadoRegras, build_regras, tem_dados_fiscais, validate_uf, write_analise_report,
                    write_ncm_cadastrar_report, write_regras)
from fiscal_db import connect as connect_fiscal_db
from fiscal_service import FiscalService
from kb_api import build_router as build_kb_router
from kb_repository import KnowledgeBase, create_kb_engine
from obrigatorios import garantir_obrigatorios, ocultar_do_cardapio
from planilha_importacao import checar_regime, e_planilha_importacao, ler_planilha_importacao
from produto_fiscal import aplicar_fiscal_produtos
from reader import read_client_file
from totvs_catalog import registrar_recusados
from transformer import transform
from validator import ValidationError, validate
from writer import write_error_report, write_output

_BASE = Path(__file__).parent
_TEMPLATE = _BASE / "PlanilhaImportaçãoLojaComValidação.xlsm"
_TEMPLATE_REGRAS = _BASE / "ImportacaoRegraNCMDadosFiscais.xlsx"
_EXTENSOES = (".xls", ".xlsx", ".xlsm", ".csv")

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger("api")


def _load_fiscal_service() -> FiscalService | None:
    try:
        service = FiscalService(connect_fiscal_db(readonly=True))
    except (FileNotFoundError, OSError) as exc:
        logger.warning(json.dumps({"event": "base_fiscal_indisponivel", "erro": str(exc)}, ensure_ascii=False))
        return None
    if not service.has_data():
        logger.warning(json.dumps({"event": "base_fiscal_vazia"}, ensure_ascii=False))
        return None
    return service


_FISCAL = _load_fiscal_service()

_KB: KnowledgeBase | None = None
_KB_LOCK = threading.Lock()


def get_kb() -> KnowledgeBase:
    """Conecta na primeira requisição (Supabase fora do ar não derruba as conversões)."""
    global _KB
    if _KB is None:
        # A tela dispara requisições em paralelo: sem a trava, duas criariam as tabelas ao mesmo tempo.
        with _KB_LOCK:
            if _KB is None:
                try:
                    _KB = KnowledgeBase(create_kb_engine())
                except Exception as exc:  # noqa: BLE001 - qualquer falha de conexão vira 503
                    logger.error(json.dumps({"event": "kb_indisponivel", "erro": str(exc)}, ensure_ascii=False))
                    raise HTTPException(status_code=503, detail="Base de Conhecimento indisponível.") from exc
    return _KB


app = FastAPI(title="TOTVS Food — Importação de Produtos")
app.include_router(build_kb_router(get_kb))
app.include_router(build_cnpj_router(CnpjService()))
app.mount("/static", StaticFiles(directory=str(_BASE / "static")), name="static")


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse((_BASE / "templates" / "index.html").read_text(encoding="utf-8"))


def _check_extensao(file: UploadFile) -> str:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in _EXTENSOES:
        raise HTTPException(status_code=400, detail="Formato não suportado. Use .xls, .xlsx ou .csv")
    return suffix


@app.post("/processar")
async def processar(
    file: UploadFile = File(...),
    numero_loja: str = Form(""),
    regime: str = Form(""),
    usuario: str = Form(""),
    previa: bool = Form(False),
    aplicar_sugestoes: bool = Form(True),
    excluir_ncm_totvs: bool = Form(False),
    cest_escolhidos: str = Form(""),
    ncm_escolhidos: str = Form(""),
    ordem_subgrupos: str = Form(""),
):
    suffix = _check_extensao(file)
    escolhidos = _parse_escolhidos(cest_escolhidos, 7, "cest_escolhidos")
    ncm_trocas = _parse_escolhidos(ncm_escolhidos, 8, "ncm_escolhidos")
    ordem_inicial = _parse_ordem_subgrupos(ordem_subgrupos)
    if regime and regime not in REGIMES:
        raise HTTPException(status_code=400, detail="Regime tributário inválido")

    content = await file.read()
    work_dir = Path(tempfile.mkdtemp())

    try:
        input_path = work_dir / f"input{suffix}"
        input_path.write_bytes(content)

        df = read_client_file(input_path)

        fiscal = None
        dados_genericos = not tem_dados_fiscais(df)
        if dados_genericos:  # sem nada para validar: vale o fiscal genérico do template, qualquer que seja o regime
            logger.info(json.dumps({"event": "planilha_sem_dados_fiscais", "regime": regime}, ensure_ascii=False))
        if regime and not dados_genericos:  # o produto herda a mesma regra fiscal validada da planilha de Regra NCM
            try:
                fiscal = build_regras(
                    df, regime, service=_FISCAL,
                    usuario=usuario.strip()[:100] or "anonimo",
                    arquivo=Path(file.filename or "").name[:200],
                    aplicar_sugestoes=aplicar_sugestoes or previa,
                    excluir_ncm_totvs=excluir_ncm_totvs and not previa,
                    cest_escolhidos=escolhidos,
                    ncm_escolhidos=ncm_trocas,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        df, correcoes, erros_obrigatorios = garantir_obrigatorios(df)
        df = transform(df, COLUMN_MAP, TEMPLATE_DEFAULTS, TEMPLATE_COLUMNS, FIELD_FILL_DEFAULTS)
        if fiscal:
            df = aplicar_fiscal_produtos(df, fiscal.por_linha, regime)
            correcoes = correcoes + fiscal.correcoes
        df = ocultar_do_cardapio(df)
        errors = validate(df, REQUIRED_FIELDS, FIELD_RULES) + erros_obrigatorios
        if fiscal:  # linha sem regra válida não entra com fiscal genérico errado: vai para o relatório de erros
            errors += fiscal.errors

        if previa:  # sugestões e o que ficaria fora; a planilha só é gerada após a confirmação do usuário
            return JSONResponse(_previa_json(fiscal, errors))

        invalid_idx = {e.row - 3 for e in errors}
        valid_df = df[~df.index.isin(invalid_idx)].reset_index(drop=True)

        output_path = work_dir / "output.xlsm"
        write_output(valid_df, output_path, template_path=_TEMPLATE, numero_loja=numero_loja.strip(),
                     ordem_inicial_subgrupos=ordem_inicial)
        arquivo_b64 = base64.b64encode(output_path.read_bytes()).decode()

        arquivo_erros_b64 = None
        if errors:
            error_path = work_dir / "erros.xlsx"
            write_error_report(errors, error_path)
            arquivo_erros_b64 = base64.b64encode(error_path.read_bytes()).decode()

        return JSONResponse({
            "stats": {
                "total":      len(df),
                "exportados": len(valid_df),
                "rejeitados": len(df) - len(valid_df),
            },
            "erros":          _erros_json(errors),
            "correcoes":      correcoes,
            "dados_genericos": dados_genericos,
            "avisos":         fiscal.avisos if fiscal else [],
            "arquivo":        arquivo_b64,
            "arquivo_erros":  arquivo_erros_b64,
        })
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _parse_ordem_subgrupos(raw: str) -> int:
    """Primeira ordem dos subgrupos (1 a 9999). Em branco = 1 (loja sem subgrupos no TOTVS)."""
    raw = raw.strip()
    if not raw:
        return 1
    if not re.fullmatch(r"\d{1,4}", raw) or int(raw) < 1:
        raise HTTPException(status_code=400, detail="Primeira ordem dos subgrupos deve ser um número de 1 a 9999")
    return int(raw)


def _erros_json(errors: list[ValidationError]) -> list[dict[str, Any]]:
    return [{"linha": e.row, "campo": e.field, "valor": e.value, "motivo": e.reason} for e in errors]


def _previa_json(fiscal: ResultadoRegras | None, errors: list[ValidationError]) -> dict[str, Any]:
    """Prévia: correções sugeridas e os produtos que ficariam fora da planilha com as sugestões aplicadas.
    Linha de CEST/NCM a escolher no diálogo não conta como erro: a escolha resolve."""
    grupos_cest = fiscal.grupos_cest if fiscal else {}
    grupos_ncm = fiscal.grupos_ncm if fiscal else {}
    linhas_a_escolher = {p["linha"] for g in grupos_cest.values() for p in g["produtos"]}
    return {
        "previa": True,
        "correcoes": fiscal.correcoes if fiscal else [],
        "avisos": fiscal.avisos if fiscal else [],
        "grupos_cest": [{"ncm": ncm, **g} for ncm, g in grupos_cest.items()],
        "grupos_ncm": [{"ncm": ncm, **g} for ncm, g in grupos_ncm.items()],
        "erros": _erros_json([e for e in errors if not (e.field == "CEST" and e.row in linhas_a_escolher)]),
    }


def _parse_escolhidos(raw: str, tamanho_valor: int, campo: str) -> dict[str, str]:
    """JSON {NCM(8 dígitos): código(tamanho_valor dígitos)} enviado pelo diálogo de confirmação."""
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"{campo} inválido") from exc
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and re.fullmatch(r"\d{8}", k) and isinstance(v, str) and re.fullmatch(rf"\d{{{tamanho_valor}}}", v)
        for k, v in data.items()
    ):
        raise HTTPException(status_code=400, detail=f"{campo} inválido")
    return data


@app.post("/processar-regras-ncm")
async def processar_regras_ncm(
    file: UploadFile = File(...),
    regime: str = Form(...),
    uf: str = Form("SP"),
    numero_loja: str = Form(""),
    usuario: str = Form(""),
    previa: bool = Form(False),
    aplicar_sugestoes: bool = Form(True),
    excluir_ncm_totvs: bool = Form(False),
    cest_escolhidos: str = Form(""),
    ncm_escolhidos: str = Form(""),
):
    suffix = _check_extensao(file)
    escolhidos = _parse_escolhidos(cest_escolhidos, 7, "cest_escolhidos")
    ncm_trocas = _parse_escolhidos(ncm_escolhidos, 8, "ncm_escolhidos")
    if regime not in REGIMES:
        raise HTTPException(status_code=400, detail="Regime tributário inválido")
    try:
        uf = validate_uf(uf)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    content = await file.read()
    work_dir = Path(tempfile.mkdtemp())

    try:
        input_path = work_dir / f"input{suffix}"
        input_path.write_bytes(content)

        try:
            if e_planilha_importacao(input_path):  # PlanilhaImportaçãoLoja gerada aqui: dados fiscais já corrigidos
                df, simples = ler_planilha_importacao(input_path)
                checar_regime(simples, regime)
            else:
                df = read_client_file(input_path)
            result = build_regras(
                df, regime, service=_FISCAL,
                usuario=usuario.strip()[:100] or "anonimo",
                arquivo=Path(file.filename or "").name[:200],
                aplicar_sugestoes=aplicar_sugestoes or previa,
                excluir_ncm_totvs=excluir_ncm_totvs and not previa,
                cest_escolhidos=escolhidos,
                ncm_escolhidos=ncm_trocas,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if previa:  # sugestões e o que ficaria fora; a planilha é gerada após a confirmação do usuário
            return JSONResponse(_previa_json(result, result.errors))

        output_path = work_dir / "regras.xlsx"
        write_regras(result.regras, output_path, _TEMPLATE_REGRAS, result.regime, uf, numero_loja.strip())
        arquivo_b64 = base64.b64encode(output_path.read_bytes()).decode()

        arquivo_erros_b64 = None
        if result.errors:
            error_path = work_dir / "erros.xlsx"
            write_error_report(result.errors, error_path)
            arquivo_erros_b64 = base64.b64encode(error_path.read_bytes()).decode()

        arquivo_analise_b64 = None
        if result.analise:
            analise_path = work_dir / "analise_fiscal.xlsx"
            write_analise_report(result.analise, analise_path)
            arquivo_analise_b64 = base64.b64encode(analise_path.read_bytes()).decode()

        arquivo_ncm_cadastrar_b64 = None
        if result.ncms_totvs:
            ncm_path = work_dir / "ncm_cadastrar_totvs.xlsx"
            write_ncm_cadastrar_report(result.ncms_totvs, ncm_path)
            arquivo_ncm_cadastrar_b64 = base64.b64encode(ncm_path.read_bytes()).decode()

        resumo_fiscal: dict[str, int] = {}
        for item in result.analise:
            resumo_fiscal[item["status"]] = resumo_fiscal.get(item["status"], 0) + 1

        return JSONResponse({
            "base_fiscal":      result.base_fiscal_disponivel,
            "dados_genericos":  result.dados_genericos,
            "resumo_fiscal":    resumo_fiscal,
            "analise":          result.analise,
            "correcoes":        result.correcoes,
            "avisos":           result.avisos,
            "arquivo_analise":  arquivo_analise_b64,
            "arquivo_ncm_cadastrar": arquivo_ncm_cadastrar_b64,
            "ncms_cadastrar": [{"ncm": ncm, "descricao": d["descricao"], "produtos": len(d["produtos"])}
                               for ncm, d in sorted(result.ncms_totvs.items())],
            "stats": {
                "total":      result.total_produtos,
                "exportados": result.produtos_validos,
                "rejeitados": result.total_produtos - result.produtos_validos,
                "regras":     len(result.regras),
            },
            "erros": _erros_json(result.errors),
            "arquivo":       arquivo_b64,
            "arquivo_erros": arquivo_erros_b64,
        })
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


_MAX_ERROS_BYTES = 2 * 1024 * 1024
_MAX_PLANILHA_BYTES = 20 * 1024 * 1024


@app.post("/api/fiscal/recusados")
async def registrar_recusados_totvs(erros: UploadFile = File(...), planilha: UploadFile = File(...)):
    """Aprende com o ErrosImportacao.txt do TOTVS: NCM/CEST recusados passam a ser barrados."""
    if not (erros.filename or "").lower().endswith(".txt"):
        raise HTTPException(status_code=400, detail="O arquivo de erros deve ser o ErrosImportacao.txt")
    suffix = Path(planilha.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail="A planilha importada deve ser .xlsx ou .xlsm")

    texto_bytes, planilha_bytes = await erros.read(), await planilha.read()
    if len(texto_bytes) > _MAX_ERROS_BYTES or len(planilha_bytes) > _MAX_PLANILHA_BYTES:
        raise HTTPException(status_code=413, detail="Arquivo muito grande")

    work_dir = Path(tempfile.mkdtemp())
    try:
        planilha_path = work_dir / f"planilha{suffix}"
        planilha_path.write_bytes(planilha_bytes)
        conn = connect_fiscal_db()
        try:
            recusados = registrar_recusados(conn, texto_bytes.decode("utf-8", errors="replace"), planilha_path)
        except Exception as exc:  # arquivo enviado pelo usuário: qualquer falha de leitura vira 400
            logger.warning(json.dumps({"event": "recusados_totvs_falhou", "erro": str(exc)}, ensure_ascii=False))
            raise HTTPException(status_code=400, detail="Não foi possível ler a planilha/erros enviados") from exc
        finally:
            conn.close()
        return {"recusados": [{"tipo": t, "codigo": c} for t, c in recusados]}
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _require_fiscal() -> FiscalService:
    if _FISCAL is None:
        raise HTTPException(status_code=503, detail="Base fiscal não carregada. Execute src/fiscal_import.py.")
    return _FISCAL


def _parse_data(data: str | None) -> str | None:
    if not data:
        return None
    try:
        return date.fromisoformat(data).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Data inválida (use AAAA-MM-DD)") from exc


@app.get("/api/fiscal/resumo")
async def resumo_fiscal():
    if _FISCAL is None:
        return {"disponivel": False}
    return {"disponivel": True, **_FISCAL.summary()}


@app.get("/api/fiscal/ncm/{ncm}")
async def consultar_ncm(ncm: str, data: str | None = None):
    return _require_fiscal().validate_ncm(ncm[:20], _parse_data(data))


@app.get("/api/fiscal/cest/{cest}")
async def consultar_cest(cest: str, data: str | None = None):
    return _require_fiscal().validate_cest(cest[:20], _parse_data(data))


@app.get("/api/fiscal/validar")
async def validar_ncm_cest(ncm: str, cest: str = "", data: str | None = None):
    return _require_fiscal().validate_ncm_cest(ncm[:20], cest[:20], _parse_data(data)).to_dict()
