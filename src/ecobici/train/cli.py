"""`ecobici-train`: exporta los datos, arma las features con dbt (DuckDB) y entrena.

ecobici-train export   # Postgres (ECOBICI_DB_DSN) -> data/ecobici.duckdb, schema raw
ecobici-train fit      # backtest + modelo final, registrado en MLflow
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from ecobici.config import ConfigError, db_dsn_from_env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ecobici-train")
    parser.add_argument(
        "--duckdb", type=Path, default=Path(os.environ.get("DUCKDB_PATH", "data/ecobici.duckdb"))
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("export")
    sub.add_parser("views", help="recrea las vistas raw de un DuckDB ya exportado")
    daily = sub.add_parser("daily", help="modelo por día y hora (pronóstico de próximos días)")
    daily.add_argument("--output-dir", type=Path, default=Path("artifacts/dashboard"))
    daily.add_argument("--test-months", type=int, default=3)
    daily.add_argument("--n-estimators", type=int, default=400)
    fit = sub.add_parser("fit")
    fit.add_argument("--output-dir", type=Path, default=Path("artifacts"))
    fit.add_argument("--test-months", type=int, default=3)
    fit.add_argument("--train-months", type=int, default=12, help="0: toda la historia")
    fit.add_argument("--max-train-rows", type=int, default=1_500_000)
    fit.add_argument("--n-estimators", type=int, default=400)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "export":
        from ecobici.train.export import export_raw

        try:
            export_raw(db_dsn_from_env(), args.duckdb)
        except ConfigError as e:
            logging.getLogger("ecobici.train").error("%s", e)
            return 1
        return 0

    if args.command == "views":
        from ecobici.train.export import refresh_views

        refresh_views(args.duckdb)
        return 0

    if args.command == "daily":
        from ecobici.daily.train import DailyConfig
        from ecobici.daily.train import run as run_daily

        print(
            run_daily(
                DailyConfig(
                    duckdb_path=args.duckdb,
                    output_dir=args.output_dir,
                    test_months=args.test_months,
                    n_estimators=args.n_estimators,
                )
            )
        )
        return 0

    from ecobici.train.train import TrainConfig, run

    cfg = TrainConfig(
        duckdb_path=args.duckdb,
        output_dir=args.output_dir,
        test_months=args.test_months,
        train_months=args.train_months or None,
        max_train_rows=args.max_train_rows or None,
        n_estimators=args.n_estimators,
    )
    result = run(cfg)
    print(result["report"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
