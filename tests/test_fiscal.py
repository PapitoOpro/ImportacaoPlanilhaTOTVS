# -*- coding: utf-8 -*-
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))

from fiscal import build_regras, validate_uf, write_regras  # noqa: E402


def _df(rows: list[dict[str, str]]) -> pd.DataFrame:
    base = {
        "NOME PRODUTO": "X", "NCM": "21069090", "CEST": "", "TRIBUTO": "TRIBUTADO",
        "IMPOSTO (% ICMS)": "0", "CFOP": "5101", "CST OU CSOSN": "102",
        "CST PIS": "49", "PIS CALCULO": "Percentual", "ALIQUOTA PIS": "0",
        "CST COFINS": "49", "COFINS CALCULO": "Percentual", "ALIQUOTA COFINS": "0",
        "CODIGO BENEFICIO FISCAL": "", "REDUCAO ICMS (%)": "0",
    }
    return pd.DataFrame([{**base, **r} for r in rows])


def test_agrupa_combinacoes_unicas() -> None:
    df = _df([{}, {}, {"NCM": "22030000", "CEST": "302100", "TRIBUTO": "ST", "CST OU CSOSN": "500"}])
    result = build_regras(df, "1")
    assert result.total_produtos == 3
    assert len(result.regras) == 2
    assert result.regras[1].cest == "0302100"
    assert result.regras[1].tributo == "S"


def test_simples_sem_pis_cofins_e_normal_com() -> None:
    assert build_regras(_df([{}]), "1").regras[0].pis is None
    assert build_regras(_df([{}]), "3").regras[0].pis == ("49", 0.0, None)


def test_rejeita_ncm_invalido() -> None:
    result = build_regras(_df([{"NCM": "123"}]), "1")
    assert not result.regras
    assert result.errors[0].field == "NCM"


def test_write_coluna_csosn_vs_cst(tmp_path: Path) -> None:
    template = _ROOT / "ImportacaoRegraNCMDadosFiscais.xlsx"
    regras = build_regras(_df([{}]), "1").regras

    out = tmp_path / "simples.xlsx"
    write_regras(regras, out, template, "1", "SP", "1")
    ws = openpyxl.load_workbook(out)["Dados Básicos"]
    assert (ws["G2"].value, ws["H2"].value) == (None, "102")

    out = tmp_path / "normal.xlsx"
    write_regras(regras, out, template, "3", "SP", "1")
    ws = openpyxl.load_workbook(out)["Dados Básicos"]
    assert (ws["G2"].value, ws["H2"].value) == ("102", None)


def test_uf_invalida() -> None:
    assert validate_uf(" sp ") == "SP"
    with pytest.raises(ValueError):
        validate_uf("XX")


def test_bloco_fiscal_em_branco_vira_sugestao_no_simples() -> None:
    df = _df([{"TRIBUTO": "", "CFOP": "", "CST OU CSOSN": ""}])
    result = build_regras(df, "1")
    regra = result.regras[0]
    assert (regra.tributo, regra.cfop, regra.cst_csosn) == ("I", "5102", "102")
    assert {c["campo"] for c in result.correcoes} == {"TRIBUTO", "CFOP", "CST ou CSOSN"}


def test_bloco_fiscal_em_branco_rejeita_sem_sugestoes_ou_no_normal() -> None:
    df = _df([{"TRIBUTO": "", "CFOP": "", "CST OU CSOSN": ""}])
    assert not build_regras(df, "1", aplicar_sugestoes=False).regras
    assert not build_regras(df, "3").regras


@pytest.mark.parametrize("csosn", ["102", "103", "300", "400", "500"])
def test_icms_em_branco_no_simples_sem_destaque_vira_sugestao_zero(csosn: str) -> None:
    df = _df([{"TRIBUTO": "T", "IMPOSTO (% ICMS)": "", "CST OU CSOSN": csosn}])
    result = build_regras(df, "1")
    assert result.errors == [] and result.produtos_validos == 1
    assert (result.regras[0].tributo, result.regras[0].imposto) == ("T", 0.0)
    assert [(c["campo"], c["para"]) for c in result.correcoes] == [("IMPOSTO (% ICMS)", "0")]


@pytest.mark.parametrize("regime, csosn, aplicar", [("1", "101", True), ("1", "102", False), ("3", "00", True)])
def test_icms_em_branco_continua_erro_com_destaque_sem_sugestao_ou_no_normal(
    regime: str, csosn: str, aplicar: bool
) -> None:
    df = _df([{"TRIBUTO": "T", "IMPOSTO (% ICMS)": "", "CST OU CSOSN": csosn}])
    result = build_regras(df, regime, aplicar_sugestoes=aplicar)
    assert [e.field for e in result.errors] == ["IMPOSTO (% ICMS)"]
