"""离线生成批量归属回执表的 MySQL DDL。"""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable
from models import BatchImpairmentBulkReceipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-sql", type=Path, required=True)
    target = parser.parse_args().write_sql
    sql = CreateTable(BatchImpairmentBulkReceipt.__table__).compile(dialect=mysql.dialect())
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(sql).strip() + ";\n", encoding="utf-8")


if __name__ == "__main__":
    main()
