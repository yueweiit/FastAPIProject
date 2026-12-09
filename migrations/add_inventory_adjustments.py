"""生成盘点调整单及批次明细的 MySQL DDL。"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateColumn, CreateIndex, CreateTable
from models import InventoryAdjustment, InventoryAdjustmentLine, InventoryStockCount


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-sql", type=Path, required=True)
    parser.add_argument("--upgrade-stock-counts", action="store_true", help="为旧盘点表追加业务时间和逐批版本列")
    parser.add_argument("--upgrade-adjustments", action="store_true", help="为已经存在的两张调整表生成增量DDL")
    args = parser.parse_args()
    target = args.write_sql
    dialect = mysql.dialect()
    statements = []

    def add_columns(model, *names):
        table = model.__table__
        columns = [f"ADD COLUMN {CreateColumn(table.c[name]).compile(dialect=dialect)}" for name in names]
        statements.append(f"ALTER TABLE {table.name}\n  " + ",\n  ".join(columns))

    if args.upgrade_stock_counts:
        add_columns(InventoryStockCount, "counted_at", "batch_basis_version")
    if args.upgrade_adjustments:
        add_columns(InventoryAdjustment, "request_fingerprint")
        add_columns(InventoryAdjustmentLine, "sale_detail_watermark")
    else:
        for model in (InventoryAdjustment, InventoryAdjustmentLine):
            table = model.__table__
            statements.append(str(CreateTable(table).compile(dialect=dialect)).strip())
            statements.extend(str(CreateIndex(index).compile(dialect=dialect))
                              for index in sorted(table.indexes, key=lambda index: index.name))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(";\n\n".join(statements) + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
