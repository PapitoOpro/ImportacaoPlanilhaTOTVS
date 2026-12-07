# -*- coding: utf-8 -*-
"""Copia a Base de Conhecimento de um banco para outro (ex.: Supabase → SQLite da VPS), mantendo os ids.

Uso: python src/kb_migrar.py --origem "$DATABASE_URL" --destino sqlite:////app/data/kb.db
A origem só é lida. O destino precisa estar vazio; ao final, linhas e conteúdo são conferidos."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Table, create_engine, func, insert, select
from sqlalchemy.engine import Engine

sys.path.insert(0, str(Path(__file__).parent))

from kb_repository import artigos, categorias, metadata  # noqa: E402

logger = logging.getLogger("kb_migrar")
_TABELAS: tuple[Table, ...] = (categorias, artigos)


class MigracaoError(RuntimeError):
    """Destino com dados ou cópia divergente da origem."""


def _url(url: str) -> str:
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def _assinatura(engine: Engine, tabela: Table) -> tuple[int, str]:
    """Quantidade de linhas e hash do conteúdo (exceto datas, que mudam de formato entre bancos)."""
    colunas = [c for c in tabela.c if c.name not in ("criado_em", "atualizado_em")]
    with engine.connect() as conn:
        linhas = conn.execute(select(*colunas).order_by(tabela.c.id)).all()
    digest = hashlib.sha256(json.dumps([list(r) for r in linhas], ensure_ascii=False, default=str).encode())
    return len(linhas), digest.hexdigest()


def migrar(origem: Engine, destino: Engine) -> dict[str, int]:
    metadata.create_all(destino)
    with destino.connect() as conn:
        ocupadas = [t.name for t in _TABELAS if conn.execute(select(func.count()).select_from(t)).scalar()]
    if ocupadas:
        raise MigracaoError(f"Destino já tem dados em {ocupadas}; nada foi copiado")

    copiados: dict[str, int] = {}
    with origem.connect() as src, destino.begin() as dst:
        for tabela in _TABELAS:
            linhas: list[dict[str, Any]] = [dict(r) for r in src.execute(select(tabela)).mappings()]
            if linhas:
                dst.execute(insert(tabela), linhas)
            copiados[tabela.name] = len(linhas)

    for tabela in _TABELAS:
        if _assinatura(origem, tabela) != _assinatura(destino, tabela):
            raise MigracaoError(f"Cópia de {tabela.name} diverge da origem")
    logger.info(json.dumps({"event": "kb_migrada", **copiados}, ensure_ascii=False))
    return copiados


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origem", required=True)
    parser.add_argument("--destino", required=True)
    args = parser.parse_args()
    try:
        print(migrar(create_engine(_url(args.origem)), create_engine(_url(args.destino))))
    except MigracaoError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
