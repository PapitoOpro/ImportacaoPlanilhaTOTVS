# -*- coding: utf-8 -*-
"""Serviço de consulta/validação fiscal (NCM, CEST, NCM×CEST) sobre a base versionada.

Princípio: o serviço informa CESTs RELACIONADOS ao NCM, nunca determina um CEST automaticamente.
"""
import json
import logging
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date
from enum import Enum
from typing import Any

from fiscal_codes import format_cest, format_ncm, normalize_cest, normalize_ncm

logger = logging.getLogger(__name__)


class StatusFiscal(str, Enum):
    VALID = "VALID"
    INVALID_NCM = "INVALID_NCM"
    INVALID_CEST = "INVALID_CEST"
    NCM_CEST_MISMATCH = "NCM_CEST_MISMATCH"
    MULTIPLE_CEST = "MULTIPLE_CEST"
    NO_CEST = "NO_CEST"
    NEEDS_REVIEW = "NEEDS_REVIEW"


@dataclass(frozen=True)
class NcmInfo:
    code: str
    description: str
    start: str | None
    end: str | None
    source: str
    version: str


@dataclass(frozen=True)
class CestInfo:
    code: str
    description: str
    segment: str
    start: str | None
    end: str | None
    source: str
    version: str


@dataclass
class NcmCestValidation:
    status: StatusFiscal
    ncm: str
    cest: str
    reference_date: str
    ncm_valid: bool = False
    ncm_description: str | None = None
    cest_valid: bool | None = None
    cest_description: str | None = None
    related_cests: list[CestInfo] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    versions: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        data["ncm_formatted"] = format_ncm(self.ncm)
        data["cest_formatted"] = format_cest(self.cest)
        for c in data["related_cests"]:
            c["code_formatted"] = format_cest(c["code"])
        return data


def _ref(reference_date: date | str | None) -> str:
    if reference_date is None:
        return date.today().isoformat()
    if isinstance(reference_date, date):
        return reference_date.isoformat()
    return date.fromisoformat(reference_date).isoformat()


# Linha vigente na data: dentre as versões da mesma chave, vale a da importação mais recente.
_VIGENTE = """
    (inicio_vigencia IS NULL OR inicio_vigencia <= :d)
    AND (fim_vigencia IS NULL OR fim_vigencia >= :d)
"""


class FiscalService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # ------------------------------------------------------------------ consultas

    def get_ncm(self, ncm: str, reference_date: date | str | None = None) -> NcmInfo | None:
        code = normalize_ncm(ncm)
        if not code:
            return None
        row = self._conn.execute(
            f"SELECT * FROM ncm WHERE codigo = :c AND {_VIGENTE} "
            "ORDER BY importacao_id DESC, inicio_vigencia IS NULL, inicio_vigencia DESC LIMIT 1",
            {"c": code, "d": _ref(reference_date)},
        ).fetchone()
        return NcmInfo(row["codigo"], row["descricao"], row["inicio_vigencia"], row["fim_vigencia"],
                       row["fonte"], row["versao"]) if row else None

    def get_cest(self, cest: str, reference_date: date | str | None = None) -> CestInfo | None:
        code = normalize_cest(cest)
        if not code:
            return None
        row = self._conn.execute(
            f"SELECT * FROM cest WHERE codigo = :c AND {_VIGENTE} "
            "ORDER BY importacao_id DESC, inicio_vigencia IS NULL, inicio_vigencia DESC LIMIT 1",
            {"c": code, "d": _ref(reference_date)},
        ).fetchone()
        return self._cest_info(row) if row else None

    def get_cests_by_ncm(self, ncm: str, reference_date: date | str | None = None) -> list[CestInfo]:
        """CESTs cujo item do Convênio abrange o NCM (NCM completo ou prefixo), vigentes na data."""
        code = normalize_ncm(ncm)
        if not code:
            return []
        rows = self._conn.execute(
            f"""
            SELECT DISTINCT c.* FROM cest c
            JOIN ncm_cest nc ON nc.cest_id = c.id
            WHERE :n LIKE nc.ncm_prefixo || '%' AND {_VIGENTE.replace('inicio_', 'c.inicio_').replace('fim_', 'c.fim_')}
            ORDER BY c.codigo, c.importacao_id DESC, c.inicio_vigencia IS NULL, c.inicio_vigencia DESC
            """,
            {"n": code, "d": _ref(reference_date)},
        ).fetchall()
        por_codigo: dict[str, CestInfo] = {}
        for row in rows:
            por_codigo.setdefault(row["codigo"], self._cest_info(row))
        return list(por_codigo.values())

    def _totvs_count(self, table: str) -> int:
        try:
            return self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.OperationalError:  # base criada antes do catálogo TOTVS
            return 0

    def has_totvs_catalog(self) -> bool:
        """Há conhecimento do TOTVS: catálogo exportado e/ou códigos recusados em importações."""
        return bool(self._totvs_count("totvs_catalogo") or self._totvs_count("totvs_recusados"))

    def in_totvs_catalog(self, tipo: str, code: str) -> bool:
        """True se o TOTVS aceita o código: não foi recusado e, havendo catálogo, está cadastrado e ativo."""
        if self._totvs_count("totvs_recusados") and self._conn.execute(
            "SELECT 1 FROM totvs_recusados WHERE tipo = ? AND codigo = ?", (tipo, code)
        ).fetchone():
            return False
        if not self._conn.execute("SELECT 1 FROM totvs_catalogo WHERE tipo = ? LIMIT 1", (tipo,)).fetchone():
            return True  # nada carregado para este tipo: não há base para contestar
        row =self._conn.execute(
            "SELECT ativo FROM totvs_catalogo WHERE tipo = ? AND codigo = ?", (tipo, code)
        ).fetchone()
        return bool(row and row["ativo"])

    def cest_recusado(self, code: str) -> bool:
        """CEST recusado numa importação real do TOTVS (registrado a partir do ErrosImportacao.txt)."""
        if not self._totvs_count("totvs_recusados"):
            return False
        return self._conn.execute(
            "SELECT 1 FROM totvs_recusados WHERE tipo = 'CEST' AND codigo = ?", (code,)
        ).fetchone() is not None

    def totvs_cest_candidates(self, ncm: str, reference_date: date | str | None = None) -> list[str]:
        """CESTs oficialmente relacionados ao NCM que também estão cadastrados no TOTVS."""
        return [c.code for c in self.get_cests_by_ncm(ncm, reference_date) if self.in_totvs_catalog("CEST", c.code)]

    def ncm_successors(self, ncm: str, reference_date: date | str | None = None) -> list[NcmInfo]:
        """NCM que deixou de existir (desdobrado/extinto): NCMs vigentes do mesmo prefixo (7, senão 6 dígitos)
        que o TOTVS aceita. Vazio se o NCM ainda é vigente: o NCM nunca é trocado só por faltar no TOTVS."""
        code = normalize_ncm(ncm)
        if not code or self.get_ncm(code, reference_date):
            return []
        for tamanho in (7, 6):
            rows = self._conn.execute(
                f"SELECT DISTINCT codigo FROM ncm WHERE codigo LIKE :p AND codigo <> :c AND {_VIGENTE} ORDER BY codigo",
                {"p": code[:tamanho] + "%", "c": code, "d": _ref(reference_date)},
            ).fetchall()
            infos = [i for r in rows if (i := self.get_ncm(r["codigo"], reference_date))
                     and self.in_totvs_catalog("NCM", i.code)]
            if infos:
                return infos
        return []

    def ncm_generics(self, ncm: str, reference_date: date | str | None = None, limite: int = 8) -> list[NcmInfo]:
        """NCMs genéricos da mesma posição (4 dígitos) vigentes na Receita e aceitos pelo TOTVS, do mais
        parecido ao menos. Alternativa quando não há sucessor: o produto entra na planilha e o NCM é ajustado depois."""
        code = normalize_ncm(ncm)
        if not code:
            return []
        rows = self._conn.execute(
            f"SELECT DISTINCT codigo FROM ncm WHERE codigo LIKE :p AND codigo <> :c AND {_VIGENTE} ORDER BY codigo",
            {"p": code[:4] + "%", "c": code, "d": _ref(reference_date)},
        ).fetchall()

        def proximidade(c: str) -> int:
            return len(next((c[:n] for n in range(8, 0, -1) if code.startswith(c[:n])), ""))

        infos = [i for r in rows if (i := self.get_ncm(r["codigo"], reference_date))
                 and self.in_totvs_catalog("NCM", i.code)]
        return sorted(infos, key=lambda i: (-proximidade(i.code), i.code))[:limite]

    def has_data(self) -> bool:
        tipos = {r["tipo"] for r in self._conn.execute("SELECT DISTINCT tipo FROM importacao")}
        return {"NCM", "CEST"} <= tipos

    def summary(self) -> dict[str, Any]:
        """Totais vigentes e última importação por tipo (painel inicial)."""
        hoje = {"d": _ref(None)}
        ncms = self._conn.execute(f"SELECT COUNT(DISTINCT codigo) FROM ncm WHERE {_VIGENTE}", hoje).fetchone()[0]
        cests = self._conn.execute(f"SELECT COUNT(DISTINCT codigo) FROM cest WHERE {_VIGENTE}", hoje).fetchone()[0]
        importacoes = {
            r["tipo"]: {"versao": r["versao"], "fonte": r["fonte"], "data": r["data_importacao"],
                        "oficial": bool(r["fonte_oficial"])}
            for r in self._conn.execute(
                "SELECT * FROM importacao i WHERE id = (SELECT MAX(id) FROM importacao WHERE tipo = i.tipo)")
        }
        return {"ncms_vigentes": ncms, "cests_vigentes": cests, "importacoes": importacoes}

    # ------------------------------------------------------------------ validações

    # Regra da calculadora oficial (NcmAplicavelService): classificação com anexo vigente só vale para NCM coberto
    # por prefixo no anexo (A), exceto quando uma exceção vigente o cobre e nenhum vínculo sem exceção o cobre.
    _IBS_CBS_APLICAVEL = """
        SELECT DISTINCT c.cclasstrib, c.descricao FROM ibs_cbs_classificacao c
        WHERE EXISTS (
            SELECT 1 FROM ncm_ibs_cbs v
            WHERE v.classificacao_id = c.id AND substr(:n, 1, length(v.ncm_prefixo)) = v.ncm_prefixo
              AND :d BETWEEN v.inicio_vigencia AND COALESCE(v.fim_vigencia, :d))
        AND NOT (
            EXISTS (
                SELECT 1 FROM ncm_ibs_cbs_excecao e JOIN ncm_ibs_cbs v ON v.id = e.vinculo_id
                WHERE v.classificacao_id = c.id AND substr(:n, 1, length(v.ncm_prefixo)) = v.ncm_prefixo
                  AND substr(:n, 1, length(e.ncm_prefixo)) = e.ncm_prefixo
                  AND :d BETWEEN e.inicio_vigencia AND COALESCE(e.fim_vigencia, :d))
            AND NOT EXISTS (
                SELECT 1 FROM ncm_ibs_cbs v LEFT JOIN ncm_ibs_cbs_excecao e ON e.vinculo_id = v.id
                WHERE v.classificacao_id = c.id AND substr(:n, 1, length(v.ncm_prefixo)) = v.ncm_prefixo
                  AND :d BETWEEN v.inicio_vigencia AND COALESCE(v.fim_vigencia, :d)
                  AND (e.id IS NULL OR :d NOT BETWEEN e.inicio_vigencia AND COALESCE(e.fim_vigencia, :d)))
        )
        ORDER BY c.cclasstrib
    """
    _IBS_CBS_PROXIMA_VIGENCIA = "2027-01-01"  # início da CBS plena; mostra o que passa a valer após a data de referência

    def classificar_ibs_cbs(self, ncm: str, reference_date: date | str | None = None) -> dict[str, Any]:
        """Conferência IBS/CBS por NCM (somente informativa; nunca escolhe entre candidatas).

        PADRAO: nenhuma classificação com anexo cobre o NCM. REVISAR: há classificações candidatas a confirmar
        com o cliente (vigentes na data ou a partir de 01/01/2027). SEM_BASE: base IBS/CBS não importada
        (src/ibs_cbs_import.py)."""
        code = normalize_ncm(ncm)
        try:
            versao = self._conn.execute("SELECT versao FROM ibs_cbs_versao WHERE id = 1").fetchone()
        except sqlite3.OperationalError:  # base fiscal anterior às tabelas IBS/CBS
            versao = None
        if versao is None or not code:
            return {"status": "SEM_BASE", "versao": None, "candidatas": []}
        ref = _ref(reference_date)
        datas = [(ref, "vigente")]
        if ref < self._IBS_CBS_PROXIMA_VIGENCIA:
            datas.append((self._IBS_CBS_PROXIMA_VIGENCIA, f"a partir de {self._IBS_CBS_PROXIMA_VIGENCIA}"))
        candidatas: dict[str, dict[str, str]] = {}
        for data, rotulo in datas:
            for row in self._conn.execute(self._IBS_CBS_APLICAVEL, {"n": code, "d": data}):
                candidatas.setdefault(row["cclasstrib"], {
                    "cclasstrib": row["cclasstrib"], "descricao": row["descricao"], "vigencia": rotulo})
        lista = sorted(candidatas.values(), key=lambda c: c["cclasstrib"])
        return {"status": "REVISAR" if lista else "PADRAO", "versao": versao["versao"], "candidatas": lista}

    def sugerir_pis_cofins(self, ncm: str, reference_date: date | str | None = None) -> dict[str, Any]:
        """CST de PIS/COFINS na REVENDA pelas tabelas 4.3.10 a 4.3.13 da EFD-Contribuições (somente sugestão).

        SUGESTAO: uma única resposta inequívoca. REVISAR: CSTs conflitantes ou regra restrita a EX da TIPI.
        SEM_REGRA: NCM fora das tabelas. SEM_BASE: tabelas não importadas (src/pis_cofins_import.py)."""
        code = normalize_ncm(ncm)
        try:
            versoes = {r["tabela"]: r["versao"]
                       for r in self._conn.execute("SELECT tabela, versao FROM pis_cofins_versao")}
        except sqlite3.OperationalError:  # base fiscal anterior às tabelas de PIS/COFINS
            versoes = {}
        if not versoes or not code:
            return {"status": "SEM_BASE", "cst": None, "fontes": [], "versoes": {}}
        rows = self._conn.execute(
            "SELECT tabela, codigo, descricao, cst, excecoes, restrito FROM pis_cofins_ncm "
            "WHERE substr(:n, 1, length(ncm_prefixo)) = ncm_prefixo AND :d BETWEEN inicio AND COALESCE(fim, :d) "
            "ORDER BY tabela, codigo",
            {"n": code, "d": _ref(reference_date)},
        ).fetchall()
        validas = [r for r in rows if not any(code.startswith(e) for e in r["excecoes"].split(";") if e)]
        fontes = [{"tabela": r["tabela"], "codigo": r["codigo"], "descricao": r["descricao"], "cst": r["cst"]}
                  for r in validas]
        if not validas:
            return {"status": "SEM_REGRA", "cst": None, "fontes": [], "versoes": versoes}
        csts = {r["cst"] for r in validas}
        # Linha restrita a EX da TIPI não vale para o NCM inteiro: só confirma/contradiz o CST das linhas gerais.
        if len(csts) == 1 and any(not r["restrito"] for r in validas):
            return {"status": "SUGESTAO", "cst": csts.pop(), "fontes": fontes[:1], "versoes": versoes}
        return {"status": "REVISAR", "cst": None, "fontes": fontes, "versoes": versoes}

    def validate_ncm(self, ncm: str, reference_date: date | str | None = None) -> dict[str, Any]:
        info = self.get_ncm(ncm, reference_date)
        cests = self.get_cests_by_ncm(ncm, reference_date) if info else []
        return {
            "ncm": normalize_ncm(ncm) or str(ncm),
            "valid": info is not None,
            "description": info.description if info else None,
            "cests": [{"code": c.code, "description": c.description} for c in cests],
        }

    def validate_cest(self, cest: str, reference_date: date | str | None = None) -> dict[str, Any]:
        info = self.get_cest(cest, reference_date)
        return {
            "cest": normalize_cest(cest) or str(cest),
            "valid": info is not None,
            "description": info.description if info else None,
        }

    def validate_ncm_cest(
        self, ncm: str, cest: str | None = None, reference_date: date | str | None = None
    ) -> NcmCestValidation:
        ref = _ref(reference_date)
        ncm_code = normalize_ncm(ncm)
        cest_raw = str(cest or "").strip()
        cest_code = normalize_cest(cest_raw) if cest_raw else ""
        result = NcmCestValidation(StatusFiscal.NEEDS_REVIEW, ncm_code or str(ncm or ""), cest_code or cest_raw, ref)

        ncm_info = self.get_ncm(ncm_code, ref) if ncm_code else None
        if ncm_info is None:
            result.status = StatusFiscal.INVALID_NCM
            result.messages.append(
                "NCM inválido: formato incorreto (deve ter 8 dígitos)." if not ncm_code
                else f"NCM inválido: não encontrado na tabela oficial vigente em {ref}."
            )
            result.messages.append("Verifique o cadastro fiscal do produto.")
            return result

        result.ncm_valid = True
        result.ncm_description = ncm_info.description
        result.versions["ncm"] = f"{ncm_info.source} | {ncm_info.version}"
        result.related_cests = self.get_cests_by_ncm(ncm_code, ref)
        relacionados = {c.code for c in result.related_cests}
        result.messages.append("NCM válido.")

        if cest_raw:
            cest_info = self.get_cest(cest_code, ref) if cest_code else None
            if cest_info is None:
                result.status = StatusFiscal.INVALID_CEST
                result.cest_valid = False
                result.messages.append(
                    "CEST inválido: formato incorreto (deve ter 7 dígitos)." if not cest_code
                    else f"CEST inválido: não encontrado no Convênio ICMS 142/18 vigente em {ref}."
                )
                return result

            result.cest_valid = True
            result.cest_description = cest_info.description
            result.versions["cest"] = f"{cest_info.source} | {cest_info.version}"
            if cest_code in relacionados:
                result.status = StatusFiscal.VALID
                result.messages.append("CEST válido. Relação NCM × CEST encontrada.")
                if len(relacionados) > 1:
                    result.messages.append(
                        f"Atenção: existem {len(relacionados)} CESTs relacionados a este NCM; "
                        "confirme se o informado corresponde ao enquadramento da mercadoria."
                    )
            else:
                result.status = StatusFiscal.NCM_CEST_MISMATCH
                result.messages.append(
                    "CEST válido isoladamente, porém não foi encontrada relação entre este NCM e CEST."
                )
            return result

        if not relacionados:
            result.status = StatusFiscal.NO_CEST
            result.messages.append("Não foram encontrados CESTs relacionados.")
        elif len(relacionados) == 1:
            result.status = StatusFiscal.NEEDS_REVIEW
            result.messages.append(
                "CEST não informado. Foi encontrada relação entre o NCM e 1 CEST; a aplicação depende "
                "do enquadramento da mercadoria (substituição tributária). Não aplicado automaticamente."
            )
        else:
            result.status = StatusFiscal.MULTIPLE_CEST
            result.messages.append(
                f"CEST não informado. Foram encontrados {len(relacionados)} CESTs possíveis. "
                "Não determinado automaticamente; necessário analisar descrição/enquadramento da mercadoria."
            )
        return result

    # ------------------------------------------------------------------ auditoria

    def audit(self, validation: NcmCestValidation, usuario: str, arquivo: str, produto: str = "") -> None:
        logger.info(json.dumps({
            "event": "validacao_fiscal",
            "data": validation.reference_date,
            "usuario": usuario,
            "arquivo": arquivo,
            "produto": produto,
            "ncm": validation.ncm,
            "cest": validation.cest,
            "resultado": validation.status.value,
            "versoes": validation.versions,
        }, ensure_ascii=False))

    @staticmethod
    def _cest_info(row: sqlite3.Row) -> CestInfo:
        return CestInfo(row["codigo"], row["descricao"], row["segmento"], row["inicio_vigencia"],
                        row["fim_vigencia"], row["fonte"], row["versao"])
