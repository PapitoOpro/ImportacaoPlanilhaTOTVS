# -*- coding: utf-8 -*-
"""Lê a PlanilhaImportaçãoLoja.xlsm gerada no site (aba Produtos) no formato da planilha do cliente.

Assim a Regra NCM sai com os mesmos dados fiscais já corrigidos no Cadastro de Produtos."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import openpyxl
import pandas as pd

from fiscal import _FIRST_DATA_ROW, REGIMES, _SIMPLES
from obrigatorios import OBRIGATORIOS

logger = logging.getLogger(__name__)

_ABA = "Produtos"
_ASSINATURA = {"COD_NCM", "CST_CSOSN_Venda", "CFOP_Venda"}
_PRIMEIRA_LINHA = 2  # linha 1 = cabeçalho na planilha gerada

# coluna da planilha gerada → coluna da planilha do cliente (como o reader normaliza)
_COLUNAS: dict[str, str] = {
    "Código Produto": "CODIGO PRODUTO VENDA",
    "Nome Produto": "NOME PRODUTO",
    "COD_NCM": "NCM",
    "Cod_CEST": "CEST",
    "Tributo": "TRIBUTO",
    "Imposto": "IMPOSTO (% ICMS)",
    "CFOP_Venda": "CFOP",
    "CST_CSOSN_Venda": "CST OU CSOSN",
    "Redução ICMS": "REDUCAO ICMS (%)",
    "CodigoBeneficioRBC": "CODIGO BENEFICIO FISCAL",
    "CST_PIS": "CST PIS",
    "PIS_Tipo_Calculo": "PIS CALCULO",
    "PIS": "ALIQUOTA PIS",
    "CST_COFINS": "CST COFINS",
    "COFINS_Tipo_Calculo": "COFINS CALCULO",
    "COFINS": "ALIQUOTA COFINS",
}
_CODIGOS_SISTEMA = {codigo for codigo, _, _ in OBRIGATORIOS}


def e_planilha_importacao(path: Path) -> bool:
    """True para a planilha gerada pelo Cadastro de Produtos (aba Produtos com as colunas fiscais do TOTVS)."""
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        return False
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        if _ABA not in wb.sheetnames:
            return False
        cabecalho = next(wb[_ABA].iter_rows(max_row=1, values_only=True), ())
        return _ASSINATURA <= {str(c).strip() for c in cabecalho if c is not None}
    finally:
        wb.close()


def ler_planilha_importacao(path: Path) -> tuple[pd.DataFrame, bool | None]:
    """DataFrame no formato do cliente e se a planilha foi gerada no Simples (coluna CSOSN; None se em branco).

    As taxas incluídas pelo sistema (999/997) ficam fora: não vieram do cliente.
    O índice é ajustado para que as linhas dos relatórios batam com a linha do Excel da planilha gerada."""
    bruto = pd.read_excel(path, sheet_name=_ABA, dtype=str, engine="openpyxl")
    bruto = bruto.dropna(how="all")
    codigos = bruto["Código Produto"].fillna("").str.strip()
    bruto = bruto[~codigos.isin(_CODIGOS_SISTEMA)]

    df = pd.DataFrame({destino: bruto[origem] if origem in bruto.columns else pd.Series(dtype=str)
                       for origem, destino in _COLUNAS.items()}, index=bruto.index).fillna("")
    df.index = df.index + _PRIMEIRA_LINHA - _FIRST_DATA_ROW

    marcas = set(bruto["CSOSN"].dropna().str.strip()) - {""} if "CSOSN" in bruto.columns else set()
    simples = None if len(marcas) != 1 else marcas == {"1"}
    logger.info(json.dumps({"event": "planilha_importacao_lida", "arquivo": path.name,
                            "produtos": len(df), "simples": simples}, ensure_ascii=False))
    return df, simples


def checar_regime(simples: bool | None, regime: str) -> None:
    """A Regra NCM precisa do mesmo regime usado para gerar a planilha (CST × CSOSN)."""
    if simples is None or (regime in _SIMPLES) == simples:
        return
    usado = "Simples Nacional" if simples else REGIMES["3"]
    raise ValueError(f"A planilha foi gerada no {usado} e o regime escolhido é {REGIMES[regime]}. "
                     f"Escolha o mesmo regime ou gere a planilha de novo.")
