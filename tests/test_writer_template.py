# -*- coding: utf-8 -*-
from pathlib import Path
import sys
from zipfile import ZipFile

import openpyxl
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from config import TEMPLATE_COLUMNS  # noqa: E402
from writer import write_output  # noqa: E402


TEMPLATE = ROOT / "PlanilhaImportaçãoLojaComValidação.xlsm"


def test_output_matches_current_macro_template_and_preserves_ibs_cbs(tmp_path: Path) -> None:
    source = openpyxl.load_workbook(TEMPLATE, read_only=True, keep_vba=True)
    try:
        expected_headers = [cell.value for cell in source["Produtos"][1]]
    finally:
        source.close()
    assert TEMPLATE_COLUMNS == expected_headers

    record = {column: "" for column in TEMPLATE_COLUMNS}
    record.update({
        "Código Produto": "123",
        "Nome Produto": "PRODUTO TESTE",
        "Grupo": "GRUPO TESTE",
        "SubGrupo": "SUBGRUPO TESTE",
        "CST_IBS_CBS": "CST",
        "ClassTribIBSCBS": "CLASSIFICACAO",
        "PercentualCBS": "0,9",
        "PercentualIBSUF": "0,1",
        "PercentualIBSMun": "0",
    })
    output = tmp_path / "output.xlsm"
    write_output(pd.DataFrame([record], columns=TEMPLATE_COLUMNS), output, TEMPLATE)

    result = openpyxl.load_workbook(output, read_only=True, keep_vba=True, data_only=True)
    try:
        ws = result["Produtos"]
        assert [cell.value for cell in ws[1]] == expected_headers
        assert [ws.cell(2, TEMPLATE_COLUMNS.index(column) + 1).value for column in (
            "CST_IBS_CBS",
            "ClassTribIBSCBS",
            "PercentualCBS",
            "PercentualIBSUF",
            "PercentualIBSMun",
        )] == ["CST", "CLASSIFICACAO", "0,9", "0,1", "0"]
    finally:
        result.close()

    with ZipFile(output) as workbook:
        assert "xl/vbaProject.bin" in workbook.namelist()


def test_ordem_dos_subgrupos_comeca_no_valor_informado() -> None:
    """Loja que já tem subgrupos no TOTVS: os novos não podem repetir uma ordem já usada (TOTVS recusa)."""
    from writer import _build_grupo_subgrupo

    df = pd.DataFrame({"Grupo": ["ALIMENTOS", "BEBIDAS", "ALIMENTOS"], "SubGrupo": ["PASTEIS", "SUCOS", "SALGADOS"]})
    ordens = lambda entries: [(e["Descrição"], e["Ordem"]) for e in entries]  # noqa: E731
    assert ordens(_build_grupo_subgrupo(df)) == \
        [("ALIMENTOS", 0), ("BEBIDAS", 0), ("PASTEIS", 1), ("SALGADOS", 2), ("SUCOS", 3)]
    assert ordens(_build_grupo_subgrupo(df, ordem_inicial=8))[2:] == [("PASTEIS", 8), ("SALGADOS", 9), ("SUCOS", 10)]
