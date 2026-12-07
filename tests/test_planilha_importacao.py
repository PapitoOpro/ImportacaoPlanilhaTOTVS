# -*- coding: utf-8 -*-
"""A PlanilhaImportaçãoLoja.xlsm gerada no site também serve de entrada para a Regra NCM."""
import base64
import io
import sys
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(RAIZ / "src"))

from api import app  # noqa: E402
from planilha_importacao import e_planilha_importacao, ler_planilha_importacao  # noqa: E402

_CSV = ("CODIGO PRODUTO VENDA;NOME PRODUTO;UNIDADE DE MEDIDA;GRUPO;SUBGRUPO;PRECO DE VENDA;NCM;TRIBUTO;"
        "IMPOSTO (% ICMS);CFOP;CST OU CSOSN\n"
        "1;PASTEL;UN;ALIMENTOS;PASTEIS;18,00;21069090;T;;5102;102\n"
        "2;CALDO;UN;BEBIDAS;CALDOS;9,00;21069090;T;;5102;102\n")


@pytest.fixture(scope="module")
def gerada(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Planilha gerada pelo Cadastro de Produtos, já com a sugestão de ICMS 0 aplicada."""
    resposta = TestClient(app).post("/processar", data={"regime": "1", "numero_loja": "7"},
                                    files={"file": ("c.csv", _CSV.encode(), "text/csv")})
    assert resposta.status_code == 200 and resposta.json()["stats"]["rejeitados"] == 0
    path = tmp_path_factory.mktemp("gerada") / "PlanilhaImportaçãoLoja.xlsm"
    path.write_bytes(base64.b64decode(resposta.json()["arquivo"]))
    return path


def test_reconhece_so_a_planilha_gerada(gerada: Path, tmp_path: Path) -> None:
    cliente = tmp_path / "cliente.xlsx"
    wb = openpyxl.Workbook()
    wb.active.append(["NOME PRODUTO", "NCM"])
    wb.save(cliente)
    assert e_planilha_importacao(gerada) and not e_planilha_importacao(cliente)


def test_converte_para_o_formato_do_cliente_sem_as_taxas(gerada: Path) -> None:
    df, simples = ler_planilha_importacao(gerada)
    assert simples is True
    assert list(df["NOME PRODUTO"]) == ["PASTEL", "CALDO"]  # TDS/TDE (999/997) incluídas pelo sistema ficam fora
    assert df.iloc[0][["NCM", "TRIBUTO", "IMPOSTO (% ICMS)", "CFOP", "CST OU CSOSN"]].tolist() == \
        ["21069090", "T", "0,00", "5102", "102"]


def _regras(path: Path, regime: str) -> dict:
    with path.open("rb") as f:
        return TestClient(app).post("/processar-regras-ncm", data={"regime": regime, "numero_loja": "7"},
                                    files={"file": (path.name, f)}).json()


def test_regra_ncm_a_partir_da_planilha_gerada(gerada: Path) -> None:
    data = _regras(gerada, "1")
    assert data["stats"] == {"total": 2, "exportados": 2, "rejeitados": 0, "regras": 1}
    assert data["erros"] == [] and data["correcoes"] == []  # ICMS já corrigido na geração
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(data["arquivo"])))
    valores = {str(c.value) for ws in wb.worksheets for row in ws.iter_rows() for c in row if c.value is not None}
    assert "21069090" in valores


def test_regime_diferente_do_da_planilha_gerada_e_recusado(gerada: Path) -> None:
    with gerada.open("rb") as f:
        resposta = TestClient(app).post("/processar-regras-ncm", data={"regime": "3"},
                                        files={"file": (gerada.name, f)})
    assert resposta.status_code == 400 and "Simples Nacional" in resposta.json()["detail"]
