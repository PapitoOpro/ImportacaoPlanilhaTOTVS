# -*- coding: utf-8 -*-
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kb_migrar import MigracaoError, migrar  # noqa: E402
from kb_repository import ArtigoInput, KnowledgeBase, create_kb_engine  # noqa: E402


def _origem(tmp_path: Path) -> Engine:
    engine = create_kb_engine(f"sqlite:///{(tmp_path / 'origem.db').as_posix()}")
    kb = KnowledgeBase(engine)
    kb.criar(ArtigoInput(titulo="Primeiro", categoria="Fiscal", conteudo="NCM e CEST"))
    segundo = kb.criar(ArtigoInput(titulo="Apagado depois", categoria="Geral", conteudo="x"))
    kb.criar(ArtigoInput(titulo="Terceiro", categoria="Fiscal", conteudo="Açúcar é ç", autor="R"))
    kb.excluir(segundo)  # buraco nos ids: a cópia precisa manter os ids originais
    return engine


def test_copia_categorias_e_artigos_mantendo_ids(tmp_path: Path) -> None:
    origem = _origem(tmp_path)
    destino = create_engine(f"sqlite:///{(tmp_path / 'destino.db').as_posix()}")

    assert migrar(origem, destino) == {"kb_categorias": 2, "kb_artigos": 2}

    copia = KnowledgeBase(create_kb_engine(f"sqlite:///{(tmp_path / 'destino.db').as_posix()}"))
    assert [(a["id"], a["titulo"]) for a in sorted(copia.listar("", ""), key=lambda a: a["id"])] == \
        [(1, "Primeiro"), (3, "Terceiro")]
    assert copia.obter(3)["conteudo"] == "Açúcar é ç"


def test_destino_com_dados_nao_e_sobrescrito(tmp_path: Path) -> None:
    origem = _origem(tmp_path)
    destino = create_engine(f"sqlite:///{(tmp_path / 'destino.db').as_posix()}")
    migrar(origem, destino)
    with pytest.raises(MigracaoError):
        migrar(origem, destino)
