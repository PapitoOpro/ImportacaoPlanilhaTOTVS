# -*- coding: utf-8 -*-
"""Testes da base fiscal versionada (NCM / CEST / NCM×CEST).

ATENÇÃO: todos os códigos abaixo são FICTÍCIOS (capítulo 99 / segmento 99), criados apenas para
exercitar a lógica. Não representam classificação fiscal real.
"""
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fiscal import build_regras  # noqa: E402
from fiscal_codes import format_cest, normalize_cest, normalize_ncm  # noqa: E402
from fiscal_db import connect_memory  # noqa: E402
from fiscal_import import ImportacaoError, import_cest, import_ncm, parse_cest_html  # noqa: E402
from fiscal_service import FiscalService, StatusFiscal  # noqa: E402


# ----------------------------------------------------------------------------- fixtures fictícias

def _ncm_json(itens: list[tuple[str, str, str]], ato: str = "TESTE 1/2026") -> bytes:
    nomenclaturas = [{"Codigo": "99.01", "Descricao": "Posição fictícia de teste",
                      "Data_Inicio": "01/01/2020", "Data_Fim": "31/12/9999"}]
    nomenclaturas += [
        {"Codigo": c, "Descricao": d, "Data_Inicio": ini, "Data_Fim": "31/12/9999"} for c, d, ini in itens
    ]
    return json.dumps({"Data_Ultima_Atualizacao_NCM": "teste", "Ato": ato,
                       "Nomenclaturas": nomenclaturas}).encode("utf-8")


NCM_V1 = _ncm_json([
    ("9901.10.00", "Item fictício A", "01/01/2020"),
    ("9901.20.00", "Item fictício B", "01/01/2020"),
    ("9901.30.00", "Item fictício C", "01/01/2020"),
    ("0999.10.00", "Item fictício com zero à esquerda", "01/01/2020"),
])


def _row(item: str, cest: str, ncm: str, desc: str, verde: bool = False) -> str:
    cls = "A9-2Tabelajustificadoverde" if verde else "A7-2Tabelajustificado"
    return (f'<tr><td><p class="{cls}">{item}</p></td><td><p class="{cls}">{cest}</p></td>'
            f'<td colspan="2"><p class="{cls}">{ncm}</p></td><td><p class="{cls}">{desc}</p></td></tr>')


def _rem(texto: str, anterior: bool = False) -> str:
    cls = "A8-2RemissaoAnt" if anterior else "A8-1Remissao"
    return f'<tr><td colspan="5"><p class="{cls}">{texto}</p></td></tr>'


CEST_V1 = ("<table>" + "".join([
    _row("1.0", "99.001.00", "9901.10.00", "Mercadoria fictícia 1"),
    _row("2.0", "99.002.00", "9901.20", "Mercadoria fictícia 2"),
    _row("3.0", "99.003.00", "9901.20.00", "Mercadoria fictícia 3"),
    _rem("Nova redação dada ao item 4 pelo Conv. TESTE, efeitos a partir de 01.06.24."),
    _row("4.0", "99.004.00", "9901.30.00", "Mercadoria fictícia 4 - nova redação"),
    _rem("Redação original, efeitos até 31.05.24.", anterior=True),
    _row("4.0", "99.004.00", "9901.30.00", "Mercadoria fictícia 4 - redação original", verde=True),
    _row("5.0", "99.005.00", "Capítulo 98", "Mercadoria fictícia 5 (outro capítulo)"),
]) + "</table>").encode("utf-8")


@pytest.fixture()
def conn() -> sqlite3.Connection:
    c = connect_memory()
    import_ncm(c, NCM_V1, data_importacao=date(2026, 1, 1))
    import_cest(c, CEST_V1, data_importacao=date(2026, 1, 1))
    return c


@pytest.fixture()
def svc(conn: sqlite3.Connection) -> FiscalService:
    return FiscalService(conn)


# ----------------------------------------------------------------------------- normalização

@pytest.mark.parametrize("raw,expected", [
    ("9901.10.00", "99011000"), ("99011000", "99011000"), (" 9901.10.00 ", "99011000"),
    ("9991000.0", "09991000"), ("9991000", "09991000"), ("123", ""), ("", ""),
])
def test_normalize_ncm(raw: str, expected: str) -> None:
    assert normalize_ncm(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("99.001.00", "9900100"), ("9900100", "9900100"), ("100100", "0100100"), ("01.001.00", "0100100"), ("12", ""),
])
def test_normalize_cest(raw: str, expected: str) -> None:
    assert normalize_cest(raw) == expected
    assert not expected or format_cest(expected).count(".") == 2


# ----------------------------------------------------------------------------- NCM

def test_ncm_valido_com_e_sem_pontuacao(svc: FiscalService) -> None:
    for entrada in ("9901.10.00", "99011000"):
        res = svc.validate_ncm(entrada)
        assert res["valid"] is True
        assert res["ncm"] == "99011000"
        assert "Item fictício A" in res["description"]
        assert "Posição fictícia" in res["description"]  # hierarquia


def test_ncm_invalido(svc: FiscalService) -> None:
    assert svc.validate_ncm("9901.99.99")["valid"] is False
    v = svc.validate_ncm_cest("9901.99.99")
    assert v.status is StatusFiscal.INVALID_NCM
    assert "não encontrado" in v.messages[0]
    assert svc.validate_ncm_cest("12.34").status is StatusFiscal.INVALID_NCM


# ----------------------------------------------------------------------------- CEST

def test_cest_valido_e_invalido(svc: FiscalService) -> None:
    assert svc.validate_cest("99.001.00")["valid"] is True
    assert svc.validate_cest("9900100")["valid"] is True
    assert svc.validate_cest("99.999.99")["valid"] is False


def test_ncm_cest_compativeis(svc: FiscalService) -> None:
    v = svc.validate_ncm_cest("9901.10.00", "99.001.00")
    assert v.status is StatusFiscal.VALID
    assert v.ncm_valid and v.cest_valid


def test_ncm_cest_incompativeis(svc: FiscalService) -> None:
    v = svc.validate_ncm_cest("9901.10.00", "99.003.00")
    assert v.status is StatusFiscal.NCM_CEST_MISMATCH
    assert v.cest_valid is True
    assert "não foi encontrada relação" in v.messages[-1]


def test_cest_inexistente_com_ncm_valido(svc: FiscalService) -> None:
    v = svc.validate_ncm_cest("9901.10.00", "99.999.99")
    assert v.status is StatusFiscal.INVALID_CEST


def test_ncm_com_multiplos_cests_nao_determina(svc: FiscalService) -> None:
    # 9901.20.00 casa com 99.002.00 (prefixo 9901.20) e 99.003.00 (NCM completo)
    cests = {c.code for c in svc.get_cests_by_ncm("99012000")}
    assert cests == {"9900200", "9900300"}
    v = svc.validate_ncm_cest("99012000", "")
    assert v.status is StatusFiscal.MULTIPLE_CEST
    assert v.cest == ""
    assert "Não determinado automaticamente" in v.messages[-1]


def test_ncm_com_um_cest_relacionado_exige_revisao(svc: FiscalService) -> None:
    v = svc.validate_ncm_cest("99011000", "")
    assert v.status is StatusFiscal.NEEDS_REVIEW
    assert v.cest == ""  # nunca aplica automaticamente


def test_ncm_sem_cest(svc: FiscalService) -> None:
    v = svc.validate_ncm_cest("09991000", None)
    assert v.status is StatusFiscal.NO_CEST
    assert "Não foram encontrados CESTs relacionados" in v.messages[-1]


# ----------------------------------------------------------------------------- vigência / versionamento

def test_consulta_por_data_de_vigencia(svc: FiscalService) -> None:
    antes = svc.get_cest("9900400", "2024-05-31")
    depois = svc.get_cest("9900400", "2024-06-01")
    assert antes is not None and "redação original" in antes.description
    assert depois is not None and "nova redação" in depois.description


def test_nova_versao_ncm_preserva_historico(conn: sqlite3.Connection, svc: FiscalService) -> None:
    v2 = _ncm_json([
        ("9901.10.00", "Item fictício A - descrição revisada", "01/01/2020"),  # alterado
        ("9901.20.00", "Item fictício B", "01/01/2020"),                       # inalterado
        ("0999.10.00", "Item fictício com zero à esquerda", "01/01/2020"),
        ("9901.40.00", "Item fictício D (novo)", "01/07/2026"),                # novo
    ], ato="TESTE 2/2026")                                                     # 9901.30.00 removido
    rel = import_ncm(conn, v2, data_importacao=date(2026, 7, 1))

    assert (rel.novos, rel.alterados, rel.inativados, rel.inalterados) == (1, 1, 1, 2)
    assert "revisada" in svc.get_ncm("99011000", "2026-07-02").description
    # removido: válido antes da nova versão, inválido depois
    assert svc.get_ncm("99013000", "2026-06-30") is not None
    assert svc.get_ncm("99013000", "2026-07-01") is None
    # histórico preservado (nada excluído)
    total = conn.execute("SELECT COUNT(*) FROM ncm WHERE codigo = '99011000'").fetchone()[0]
    assert total == 2
    assert conn.execute("SELECT COUNT(*) FROM ncm").fetchone()[0] == 6
    # novo só vale a partir do início de vigência oficial
    assert svc.get_ncm("99014000", "2026-06-30") is None
    assert svc.get_ncm("99014000", "2026-07-01") is not None


def test_codigo_removido_nao_ressurge_apos_nova_versao(conn: sqlite3.Connection, svc: FiscalService) -> None:
    v2 = _ncm_json([("9901.10.00", "Item fictício A - v2", "01/01/2020")], ato="TESTE 2/2026")
    v3 = _ncm_json([("9901.20.00", "Item fictício B", "01/01/2020")], ato="TESTE 3/2026")
    import_ncm(conn, v2, data_importacao=date(2026, 3, 1))
    import_ncm(conn, v3, data_importacao=date(2026, 4, 1))
    assert svc.get_ncm("99011000", "2026-03-15").description.endswith("Item fictício A - v2")
    assert svc.get_ncm("99011000", "2026-05-01") is None


def test_importacao_duplicada_e_ignorada(conn: sqlite3.Connection) -> None:
    antes = conn.execute("SELECT COUNT(*) FROM ncm").fetchone()[0]
    rel = import_ncm(conn, NCM_V1, data_importacao=date(2026, 2, 1))
    assert rel.duplicada is True
    assert conn.execute("SELECT COUNT(*) FROM ncm").fetchone()[0] == antes
    assert import_cest(conn, CEST_V1, data_importacao=date(2026, 2, 1)).duplicada is True


def test_nova_versao_cest_preserva_historico(conn: sqlite3.Connection, svc: FiscalService) -> None:
    v2 = ("<table>" + "".join([
        _row("1.0", "99.001.00", "9901.10.00 9901.30.00", "Mercadoria fictícia 1"),  # NCM adicionado
        _row("2.0", "99.002.00", "9901.20", "Mercadoria fictícia 2"),
        _rem("Nova redação dada ao item 4 pelo Conv. TESTE, efeitos a partir de 01.06.24."),
        _row("4.0", "99.004.00", "9901.30.00", "Mercadoria fictícia 4 - nova redação"),
        _rem("Redação original, efeitos até 31.05.24.", anterior=True),
        _row("4.0", "99.004.00", "9901.30.00", "Mercadoria fictícia 4 - redação original", verde=True),
        _row("5.0", "99.005.00", "Capítulo 98", "Mercadoria fictícia 5 (outro capítulo)"),
    ]) + "</table>").encode("utf-8")  # 99.003.00 removido
    rel = import_cest(conn, v2, data_importacao=date(2026, 8, 1))

    assert (rel.alterados, rel.inativados) == (1, 1)
    assert {c.code for c in svc.get_cests_by_ncm("99013000", "2026-08-02")} == {"9900100", "9900400"}
    assert svc.get_cest("9900300", "2026-07-31") is not None
    assert svc.get_cest("9900300", "2026-08-01") is None
    assert conn.execute("SELECT COUNT(*) FROM cest WHERE codigo = '9900300'").fetchone()[0] == 1


# ----------------------------------------------------------------------------- parser CONFAZ

def test_parser_cest_vigencia_prefixos_e_capitulos() -> None:
    records, errors, duplicados = parse_cest_html(CEST_V1)
    assert not errors and duplicados == 0
    por_chave = {(r.codigo, r.inicio, r.fim): r for r in records}
    assert por_chave[("9900400", "2024-06-01", None)].descricao.endswith("nova redação")
    assert por_chave[("9900400", None, "2024-05-31")].descricao.endswith("redação original")
    assert por_chave[("9900200", None, None)].ncm_prefixos == ("990120",)
    assert por_chave[("9900500", None, None)].ncm_prefixos == ("98",)


def test_parser_cest_ignora_sem_efeitos_e_revogado() -> None:
    html = ("<table>" + "".join([
        _rem("Acrescido o item 1.1 pelo Conv. TESTE, sem efeitos.", anterior=True),
        _row("1.1", "99.001.01", "9901.10.00", "Nunca vigente", verde=True),
        _rem("Revogado o item 2 pelo Conv. TESTE, efeitos a partir de 01.01.25."),
        _row("2.0", "99.002.00", "9901.20.00", "REVOGADO"),
        _rem("Redação original, efeitos até 31.12.24.", anterior=True),
        _row("2.0", "99.002.00", "9901.20.00", "Item revogado", verde=True),
    ]) + "</table>").encode("utf-8")
    records, _, _ = parse_cest_html(html)
    assert [(r.codigo, r.fim) for r in records] == [("9900200", "2024-12-31")]


def test_parser_cest_sem_tabela() -> None:
    with pytest.raises(ImportacaoError):
        parse_cest_html(b"<html>sem dados</html>")


# ----------------------------------------------------------------------------- integração com a conversão

def _planilha(rows: list[dict[str, str]]) -> pd.DataFrame:
    base = {"NOME PRODUTO": "Produto", "NCM": "", "CEST": "", "TRIBUTO": "T", "IMPOSTO (% ICMS)": "0",
            "CFOP": "5102", "CST OU CSOSN": "102"}
    return pd.DataFrame([{**base, **r} for r in rows])


def test_conversao_nao_bloqueia_ncm_e_sinaliza_multiplos(svc: FiscalService) -> None:
    df = _planilha([
        {"NOME PRODUTO": "Válido", "NCM": "9901.10.00", "CEST": "99.001.00"},
        {"NOME PRODUTO": "NCM inexistente", "NCM": "9901.99.99"},
        {"NOME PRODUTO": "Múltiplos", "NCM": "99012000"},
        {"NOME PRODUTO": "Divergente", "NCM": "99011000", "CEST": "9900300"},
    ])
    result = build_regras(df, "1", service=svc, usuario="teste", arquivo="teste.xlsx", reference_date="2026-01-02")

    status = {a["produto"]: a["status"] for a in result.analise}
    assert status == {"Válido": "VALID", "NCM inexistente": "INVALID_NCM",
                      "Múltiplos": "MULTIPLE_CEST", "Divergente": "NCM_CEST_MISMATCH"}
    assert result.produtos_validos == 4  # NCM nunca bloqueia
    assert result.errors == []
    # CEST nunca é preenchido automaticamente
    assert {r.cest for r in result.regras if r.ncm == "99012000"} == {""}


# ----------------------------------------------------------------------------- catálogo TOTVS

def test_catalogo_totvs_importa_cest_e_ignora_aba_ncm(tmp_path: Path) -> None:
    import openpyxl
    from totvs_catalog import import_catalog

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "NCM"  # aba IBPT do export: não é a lista de NCMs do TOTVS
    ws.append(["Id", "Codigo", "Descricao", "Inativo"])
    ws.append([1, 9901100, '"Item"', 0])
    ws = wb.create_sheet("CEST")
    ws.append(["Id", "Cod_CEST", "Descricao", "Inativo"])
    ws.append([1, 9900100, "Cest", 0])
    ws.append([2, 9900200, "Cest inativo", 1])
    path = tmp_path / "totvs.xlsx"
    wb.save(path)

    conn = connect_memory()
    assert import_catalog(conn, path) == {"cest": 2}
    svc = FiscalService(conn)
    assert svc.has_totvs_catalog()
    assert svc.in_totvs_catalog("NCM", "09901100")  # sem tabela MDIC carregada: nenhum NCM é barrado
    assert svc.in_totvs_catalog("CEST", "9900100")
    assert not svc.in_totvs_catalog("CEST", "9900200")  # inativo
    assert not svc.in_totvs_catalog("CEST", "9900300")  # ausente


def test_tabela_mdic_define_quais_ncm_o_totvs_aceita(tmp_path: Path) -> None:
    from totvs_catalog import import_ncm_mdic

    csv = tmp_path / "mdic.csv"
    csv.write_text("Id;CodigoNCM;Descricao\n1;22021000;Refrigerante\n2;2012010;Carne\n3;2202;Posicao\n",
                   encoding="utf-8")
    conn = connect_memory()
    assert import_ncm_mdic(conn, csv) == 2  # 4 dígitos (posição) é ignorado; 7 dígitos recebe o zero
    svc = FiscalService(conn)
    assert svc.in_totvs_catalog("NCM", "22021000")
    assert svc.in_totvs_catalog("NCM", "02012010")
    assert not svc.in_totvs_catalog("NCM", "22029900")  # fora da tabela do sistema


class _FakeCest:
    def __init__(self, description: str) -> None:
        self.description = description


class _FakeService:
    """Catálogo fictício: código → (descrição, cadastrado no TOTVS)."""

    def __init__(self, cests: dict[str, tuple[str, bool]], ncm_ok: bool = True) -> None:
        self._c, self._ncm_ok = cests, ncm_ok

    def in_totvs_catalog(self, tipo: str, code: str) -> bool:
        return self._ncm_ok if tipo == "NCM" else self._c.get(code, ("", False))[1]

    def totvs_cest_candidates(self, ncm: str, ref: str | None) -> list[str]:
        return [c for c, (_, ok) in self._c.items() if ok]

    def cest_recusado(self, code: str) -> bool:
        return False

    def get_cests_by_ncm(self, ncm: str, ref: str | None) -> list:
        return [type("C", (), {"code": c})() for c in self._c]

    def get_cest(self, code: str, ref: str | None = None) -> _FakeCest | None:
        return _FakeCest(self._c[code][0]) if code in self._c else None

    def ncm_successors(self, ncm: str, ref: str | None = None) -> list:
        return []

    def ncm_generics(self, ncm: str, ref: str | None = None) -> list:
        return []

    def get_ncm(self, ncm: str, ref: str | None = None) -> None:
        return None

    def sugerir_pis_cofins(self, ncm: str, ref: str | None = None) -> dict:
        return {"status": "SEM_BASE", "cst": None, "fontes": [], "versoes": {}}

    def classificar_ibs_cbs(self, ncm: str, ref: str | None = None) -> dict:
        return {"status": "SEM_BASE", "versao": None, "candidatas": []}


def _regra(cest: str = "9900900", tributo: str = "T", cst: str = "102") -> "RegraFiscal":
    from fiscal import RegraFiscal
    return RegraFiscal("99011000", cest, tributo, 0.0, "5102", cst, "", None, None, None)


def test_ncm_fora_do_totvs_so_avisa() -> None:
    from fiscal import _aviso_ncm_totvs

    unico = _FakeService({"9900100": ("Cerveja", True)})
    sem_ncm = _FakeService({"9900100": ("Cerveja", True)}, ncm_ok=False)
    assert _aviso_ncm_totvs(sem_ncm, 3, "CERVEJA", _regra())["valor"] == "99011000"
    assert _aviso_ncm_totvs(unico, 3, "CERVEJA", _regra()) is None


def test_obrigatoriedade_cest_so_com_icms_st() -> None:
    from fiscal import _aplicar_obrigatoriedade

    svc = _FakeService({"9900100": ("Cerveja", True)})
    # sem ST (CSOSN 102): CEST fica em branco
    nova, erros, corr = _aplicar_obrigatoriedade(svc, 1, "CERVEJA", _regra("", "T", "102"), "1", None, True)
    assert (nova.cest, erros, corr) == ("", [], None)
    # ST (CSOSN 500): preenche pelo candidato único
    nova, erros, corr = _aplicar_obrigatoriedade(svc, 1, "CERVEJA", _regra("", "T", "500"), "1", None, True)
    assert nova.cest == "9900100" and corr["de"] == ""
    # Regime normal CST 060 (3 dígitos: origem+CST) também é ST
    nova, _, _ = _aplicar_obrigatoriedade(svc, 1, "CERVEJA", _regra("", "T", "060"), "3", None, True)
    assert nova.cest == "9900100"
    # NCM fora do Convênio: nada a preencher mesmo com ST
    vazio = _FakeService({})
    nova, erros, _ = _aplicar_obrigatoriedade(vazio, 1, "X", _regra("", "S", "500"), "1", None, True)
    assert (nova.cest, erros) == ("", [])
    # vários candidatos sem destaque: rejeita (Rejeição 806) listando opções
    amb = _FakeService({"9900100": ("Alfa", True), "9900200": ("Beta", True)})
    _, erros, _ = _aplicar_obrigatoriedade(amb, 1, "COISA", _regra("", "S", "500"), "1", None, True)
    assert "806" in erros[0].reason and "9900200" in erros[0].reason


def test_cest_informado_fora_do_catalogo_totvs_nao_e_alterado_nem_rejeitado() -> None:
    # O catálogo do TOTVS usa a numeração antiga (Conv. 92/15); o CEST do cliente vale se for oficial
    svc = _FakeService({"9900100": ("Cerveja", True)})
    svc.has_totvs_catalog = lambda: True  # type: ignore[attr-defined]
    svc.validate_ncm_cest = lambda *a, **k: type(  # type: ignore[attr-defined]
        "V", (), {"ncm_valid": True, "status": StatusFiscal.VALID, "ncm": "", "cest": "", "messages": [],
                  "to_dict": lambda self: {}})()
    svc.audit = lambda *a, **k: None  # type: ignore[attr-defined]
    df = pd.DataFrame([{"NOME PRODUTO": "CERVEJA", "NCM": "99011000", "CEST": "9900900", "TRIBUTO": "S",
                        "IMPOSTO (% ICMS)": "0", "CFOP": "5405", "CST OU CSOSN": "500"}])
    r = build_regras(df, "1", service=svc)
    assert r.produtos_validos == 1 and r.regras[0].cest == "9900900" and not r.correcoes and not r.errors


def test_aprende_ncm_recusado_pelo_totvs(tmp_path: Path) -> None:
    import openpyxl
    from totvs_catalog import registrar_recusados

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "NCM X UF"
    ws.append(["CODIGO REGRA", "UF", "NCM", "CEST"])
    ws.append([1, "SP", "99011000", None])
    ws.append([2, "SP", "99012000", "9900100"])
    planilha = tmp_path / "regras.xlsx"
    wb.save(planilha)
    erros = ("Aba: NCM X UF           | Célula: C3 | NCM Inválido.\n"
             "Aba: NCM X UF           | Célula: C3 | Object reference not set to an instance of an object.\n")

    conn = connect_memory()
    assert registrar_recusados(conn, erros, planilha) == [("NCM", "99012000")]
    svc = FiscalService(conn)
    assert svc.has_totvs_catalog()
    assert not svc.in_totvs_catalog("NCM", "99012000")  # recusado
    assert svc.in_totvs_catalog("NCM", "99011000")      # sem catálogo: aceito


def test_excluir_ncm_totvs_separa_produto_sem_derrubar_o_resto() -> None:
    class Svc(_FakeService):
        def in_totvs_catalog(self, tipo: str, code: str) -> bool:
            return code != "99012000" if tipo == "NCM" else True

        def has_totvs_catalog(self) -> bool:
            return True

        def validate_ncm_cest(self, *a, **k):  # type: ignore[no-untyped-def]
            return type("V", (), {"ncm_valid": True, "status": StatusFiscal.NO_CEST, "ncm": "", "cest": "", "messages": [],
                                  "to_dict": lambda self: {}})()

        def audit(self, *a, **k) -> None:  # type: ignore[no-untyped-def]
            return None

    df = pd.DataFrame([
        {"NOME PRODUTO": "OK", "NCM": "99011000", "CEST": "", "TRIBUTO": "I", "IMPOSTO (% ICMS)": "0",
         "CFOP": "5102", "CST OU CSOSN": "102"},
        {"NOME PRODUTO": "NCM RECUSADO", "NCM": "99012000", "CEST": "", "TRIBUTO": "I", "IMPOSTO (% ICMS)": "0",
         "CFOP": "5102", "CST OU CSOSN": "102"},
    ])
    svc = Svc({})
    mantido = build_regras(df, "1", service=svc, excluir_ncm_totvs=False)
    assert mantido.produtos_validos == 2 and [a["valor"] for a in mantido.avisos] == ["99012000"]

    excluido = build_regras(df, "1", service=svc, excluir_ncm_totvs=True)
    assert excluido.produtos_validos == 1 and not excluido.avisos
    assert [(e.field, e.value) for e in excluido.errors] == [("NCM", "99012000")]
    assert {r.ncm for r in excluido.regras} == {"99011000"}


def test_cest_ambiguo_vira_grupo_e_escolha_vale_para_o_ncm() -> None:
    from fiscal import _aplicar_obrigatoriedade

    amb = _FakeService({"9900100": ("Alfa", True), "9900200": ("Beta", True)})
    grupos: dict = {}
    _, erros, _ = _aplicar_obrigatoriedade(amb, 1, "COISA", _regra("", "S", "500"), "1", None, True, {}, grupos)
    assert erros and [o["codigo"] for o in grupos[_regra("", "S", "500").ncm]["opcoes"]] == ["9900100", "9900200"]

    ncm = _regra("", "S", "500").ncm
    nova, erros, correcao = _aplicar_obrigatoriedade(
        amb, 2, "COISA", _regra("", "S", "500"), "1", None, True, {ncm: "9900200"}, {})
    assert (nova.cest, erros, correcao["manual"]) == ("9900200", [], True)


def test_grupo_cest_sugere_agua_ou_primeira_opcao() -> None:
    from fiscal import _aplicar_obrigatoriedade

    regra = _regra("", "S", "500")
    com_agua: dict = {}
    _aplicar_obrigatoriedade(_FakeService({"0300700": ("Agua", True), "9900200": ("Beta", True)}),
                             1, "COISA", regra, "1", None, True, {}, com_agua)
    assert com_agua[regra.ncm]["sugerido"] == "0300700"

    sem_agua: dict = {}
    _aplicar_obrigatoriedade(_FakeService({"9900100": ("Alfa", True), "9900200": ("Beta", True)}),
                             1, "COISA", regra, "1", None, True, {}, sem_agua)
    assert sem_agua[regra.ncm]["sugerido"] == "9900100"


# ----------------------------------------------------------------------------- NCM extinto: sucessor aceito pelo TOTVS

@pytest.fixture()
def svc_totvs(tmp_path: Path) -> FiscalService:
    from totvs_catalog import import_ncm_mdic

    c = connect_memory()
    import_ncm(c, _ncm_json([
        ("9902.10.10", "Grupo > Item sucessor A", "01/01/2022"),
        ("9902.10.20", "Grupo > Item vigente fora do TOTVS", "01/01/2022"),
        ("9902.10.90", "Grupo > Outros", "01/01/2022"),
    ]), data_importacao=date(2026, 1, 1))
    csv = tmp_path / "mdic.csv"
    csv.write_text("Id;CodigoNCM;Descricao\n1;99021010;A\n2;99021090;Outros\n", encoding="utf-8")
    import_ncm_mdic(c, csv)
    return FiscalService(c)


def _build(svc: FiscalService, ncm: str, **kw):
    return build_regras(_planilha([{"NOME PRODUTO": "Suco", "NCM": ncm}]), "1", service=svc,
                        reference_date="2026-01-02", **kw)


def test_sucessores_so_vigentes_e_aceitos_pelo_totvs(svc_totvs: FiscalService) -> None:
    assert [i.code for i in svc_totvs.ncm_successors("99021000", "2026-01-02")] == ["99021010", "99021090"]
    assert svc_totvs.ncm_successors("99021020", "2026-01-02") == []  # vigente: nunca é trocado
    assert svc_totvs.ncm_successors("88888888", "2026-01-02") == []  # sem parentesco


def test_ncm_extinto_pede_confirmacao_e_nao_troca_sozinho(svc_totvs: FiscalService) -> None:
    result = _build(svc_totvs, "99021000")
    assert result.regras[0].ncm == "99021000"
    assert result.grupos_ncm["99021000"]["sugerido"] == "99021090"
    assert [o["codigo"] for o in result.grupos_ncm["99021000"]["opcoes"]] == ["99021010", "99021090"]
    assert not [c for c in result.correcoes if c["campo"] == "NCM"]


def test_ncm_extinto_troca_pelo_escolhido(svc_totvs: FiscalService) -> None:
    result = _build(svc_totvs, "99021000", ncm_escolhidos={"99021000": "99021090"})
    assert result.regras[0].ncm == "99021090"
    assert (result.correcoes[0]["de"], result.correcoes[0]["para"]) == ("99021000", "99021090")
    assert not result.ncms_totvs  # o NCM novo o TOTVS aceita


def test_ncm_vigente_fora_do_totvs_vai_para_lista_de_cadastro(svc_totvs: FiscalService, tmp_path: Path) -> None:
    from fiscal import write_ncm_cadastrar_report

    result = _build(svc_totvs, "99021020")
    assert result.regras[0].ncm == "99021020"
    assert result.ncms_totvs["99021020"]["vigente"] is True
    assert "vigente fora do TOTVS" in result.ncms_totvs["99021020"]["descricao"]

    import openpyxl
    out = tmp_path / "cadastrar.xlsx"
    write_ncm_cadastrar_report(result.ncms_totvs, out)
    ws = openpyxl.load_workbook(out).active
    assert [c.value for c in ws[2]][:4] == [
        "99021020", "Grupo > Item vigente fora do TOTVS",
        "Vigente na Receita, falta cadastrar no TOTVS", 1]


def test_ncm_vigente_fora_do_totvs_oferece_generico_da_mesma_posicao(svc_totvs: FiscalService) -> None:
    # 9902.10.20 é vigente mas o TOTVS não aceita: os genéricos são os da posição 9902 aceitos pelo TOTVS
    assert [i.code for i in svc_totvs.ncm_generics("99021020", "2026-01-02")] == ["99021010", "99021090"]

    result = _build(svc_totvs, "99021020")
    assert result.regras[0].ncm == "99021020"  # sem confirmação não troca
    grupo = result.grupos_ncm["99021020"]
    assert all(o["generico"] for o in grupo["opcoes"]) and grupo["sugerido"] == "99021090"
    assert not result.avisos  # a troca oferecida substitui o aviso

    result = _build(svc_totvs, "99021020", ncm_escolhidos={"99021020": "99021090"})
    assert result.regras[0].ncm == "99021090"
    assert "genérico" in result.correcoes[0]["motivo"]
    assert not result.ncms_totvs and not result.avisos


def test_aprende_cest_recusado_pelo_totvs(tmp_path: Path) -> None:
    import openpyxl
    from totvs_catalog import registrar_recusados

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "NCM X UF"
    ws.append(["CODIGO REGRA", "UF", "NCM", "CEST"])
    ws.append([1, "SP", "99011000", "9900102"])
    planilha = tmp_path / "regras.xlsx"
    wb.save(planilha)

    conn = connect_memory()
    assert registrar_recusados(conn, "Aba: NCM X UF           | Célula: D2 | CEST Inválido.\n", planilha) == \
        [("CEST", "9900102")]
    svc = FiscalService(conn)
    assert svc.cest_recusado("9900102") and not svc.cest_recusado("9900100")


class _SvcCestRecusado(_FakeService):
    """CEST 9900102 recusado numa importação real; 9900100 e 9900200 estão no catálogo do TOTVS."""

    def __init__(self) -> None:
        super().__init__({"9900102": ("Refrigerante em lata", False), "9900100": ("Refrigerante em vidro", True),
                          "9900200": ("Refresco", True), "9900101": ("Refrigerante pet", False)})

    def cest_recusado(self, code: str) -> bool:
        return code == "9900102"

    def has_totvs_catalog(self) -> bool:
        return True

    def validate_ncm_cest(self, *a, **k):  # type: ignore[no-untyped-def]
        return type("V", (), {"ncm_valid": True, "status": StatusFiscal.VALID, "ncm": "", "cest": "", "messages": [],
                              "to_dict": lambda self: {}})()

    def audit(self, *a, **k) -> None:  # type: ignore[no-untyped-def]
        return None


def _df_cest(cest: str) -> pd.DataFrame:
    return pd.DataFrame([{"NOME PRODUTO": "COCA LATA", "NCM": "99011000", "CEST": cest, "TRIBUTO": "S",
                          "IMPOSTO (% ICMS)": "0", "CFOP": "5405", "CST OU CSOSN": "500"}])


def test_cest_recusado_pede_escolha_e_nunca_derruba_o_produto() -> None:
    r = build_regras(_df_cest("9900102"), "1", service=_SvcCestRecusado())
    assert r.produtos_validos == 1 and not r.errors and r.regras[0].cest == "9900102"  # sem escolha: mantém
    grupo = r.grupos_cest_recusado["99011000:9900102"]
    assert (grupo["ncm"], grupo["cest"], grupo["sugerido"]) == ("99011000", "9900102", "9900100")  # mesma família
    assert [o["codigo"] for o in grupo["opcoes"]] == ["9900100", "9900200", "9900101"]  # aceitos pelo TOTVS antes
    assert [o["totvs"] for o in grupo["opcoes"]] == [True, True, False]
    assert grupo["produtos"] == [{"linha": 3, "produto": "COCA LATA"}]


def test_cest_recusado_trocado_pela_escolha_do_usuario() -> None:
    r = build_regras(_df_cest("9900102"), "1", service=_SvcCestRecusado(),
                     cest_trocas={"99011000:9900102": "9900200"})
    assert r.regras[0].cest == "9900200" and not r.grupos_cest_recusado
    assert [(c["campo"], c["de"], c["para"], c["manual"]) for c in r.correcoes] == \
        [("CEST", "9900102", "9900200", True)]


def test_cest_nao_recusado_fora_do_catalogo_continua_intocado() -> None:
    r = build_regras(_df_cest("9900101"), "1", service=_SvcCestRecusado())
    assert r.regras[0].cest == "9900101" and not r.grupos_cest_recusado and not r.correcoes


def test_troca_de_cest_vale_mesmo_com_o_ncm_trocado_no_mesmo_dialogo() -> None:
    """A chave do grupo é o NCM da planilha do cliente: na prévia o NCM ainda não foi trocado."""
    class Svc(_SvcCestRecusado):
        def in_totvs_catalog(self, tipo: str, code: str) -> bool:
            return code != "99012000" if tipo == "NCM" else super().in_totvs_catalog(tipo, code)

        def ncm_generics(self, ncm: str, ref: str | None = None) -> list:
            return [type("N", (), {"code": "99011000", "description": "Bebidas > Outras"})()]

    df = _df_cest("9900102").assign(NCM="99012000")
    previa = build_regras(df, "1", service=Svc())
    assert list(previa.grupos_cest_recusado) == ["99012000:9900102"]

    final = build_regras(df, "1", service=Svc(), ncm_escolhidos={"99012000": "99011000"},
                         cest_trocas={"99012000:9900102": "9900200"})
    assert (final.regras[0].ncm, final.regras[0].cest) == ("99011000", "9900200")
