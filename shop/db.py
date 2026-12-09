"""PostgreSQL access. All app tables live in the `shop` schema of DATABASE_URL."""
import json
import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS shop;
SET search_path TO shop;
CREATE TABLE IF NOT EXISTS products (
  sku TEXT PRIMARY KEY, name TEXT NOT NULL, aliases TEXT[] NOT NULL DEFAULT '{}',
  unit TEXT NOT NULL, price NUMERIC NOT NULL, bulk_rule TEXT,
  bulk_min NUMERIC, bulk_price NUMERIC, piece_price NUMERIC,
  stock NUMERIC NOT NULL DEFAULT 0, updated_at TIMESTAMPTZ DEFAULT now());
ALTER TABLE products ADD COLUMN IF NOT EXISTS full_level NUMERIC;
ALTER TABLE products ADD COLUMN IF NOT EXISTS reorder_level NUMERIC;
CREATE TABLE IF NOT EXISTS daily_prices (
  sku TEXT, day DATE DEFAULT CURRENT_DATE, price NUMERIC, PRIMARY KEY (sku, day));
CREATE TABLE IF NOT EXISTS customers (
  phone TEXT PRIMARY KEY, name TEXT, type TEXT DEFAULT 'unknown',
  credit_limit NUMERIC DEFAULT 0, balance NUMERIC DEFAULT 0,
  is_new BOOLEAN DEFAULT true, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS orders (
  id SERIAL PRIMARY KEY, phone TEXT, status TEXT NOT NULL,
  version INT DEFAULT 0, lines JSONB DEFAULT '[]', total NUMERIC DEFAULT 0,
  payment TEXT DEFAULT 'cash', delivery TEXT DEFAULT 'today',
  stock_applied BOOLEAN DEFAULT false, history BOOLEAN DEFAULT false,
  created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS order_versions (
  order_id INT, version INT, lines JSONB, total NUMERIC, delivery TEXT,
  changes JSONB, created_at TIMESTAMPTZ DEFAULT now(), PRIMARY KEY (order_id, version));
CREATE TABLE IF NOT EXISTS messages (
  id SERIAL PRIMARY KEY, phone TEXT, direction TEXT, kind TEXT, body TEXT,
  media TEXT, sig TEXT, order_id INT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS conversations (phone TEXT PRIMARY KEY, state JSONB DEFAULT '{}');
CREATE TABLE IF NOT EXISTS decisions (
  id SERIAL PRIMARY KEY, kind TEXT, phone TEXT, order_id INT, summary TEXT,
  payload JSONB DEFAULT '{}', status TEXT DEFAULT 'open', resolution TEXT,
  created_at TIMESTAMPTZ DEFAULT now(), resolved_at TIMESTAMPTZ);
CREATE TABLE IF NOT EXISTS corrections (
  id SERIAL PRIMARY KEY, phrase TEXT, phone TEXT, sku TEXT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS traces (
  id SERIAL PRIMARY KEY, message_id INT, phone TEXT, step TEXT, payload JSONB,
  tokens_in INT DEFAULT 0, tokens_out INT DEFAULT 0, ms INT DEFAULT 0,
  created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS ledger (
  id SERIAL PRIMARY KEY, day DATE DEFAULT CURRENT_DATE, phone TEXT, order_id INT,
  kind TEXT, payment TEXT, amount NUMERIC, balance_after NUMERIC, note TEXT,
  created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS deliveries (
  id SERIAL PRIMARY KEY, order_id INT, version INT, phone TEXT, status TEXT, detail TEXT,
  provider_id TEXT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS invoice_qr (
  token TEXT PRIMARY KEY, order_id INT NOT NULL, version INT NOT NULL, scans INT DEFAULT 0,
  last_scan TIMESTAMPTZ, created_at TIMESTAMPTZ DEFAULT now(), UNIQUE (order_id, version));
CREATE TABLE IF NOT EXISTS wa_checks (
  number TEXT PRIMARY KEY, exists_wa BOOLEAN, checked_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS stock_moves (
  id SERIAL PRIMARY KEY, sku TEXT, delta NUMERIC, reason TEXT, order_id INT,
  created_at TIMESTAMPTZ DEFAULT now());
"""

TABLES = ["products", "daily_prices", "customers", "orders", "order_versions", "messages",
          "conversations", "decisions", "corrections", "traces", "ledger", "stock_moves", "deliveries", "invoice_qr"]


def url():
    return os.environ["DATABASE_URL"]


@contextmanager
def conn():
    with psycopg.connect(url(), row_factory=dict_row, autocommit=False) as c:
        c.execute("SET search_path TO shop")
        yield c


def init():
    with psycopg.connect(url(), autocommit=True) as c:
        c.execute(SCHEMA)


def q(sql, params=None):
    with conn() as c:
        return c.execute(sql, params or ()).fetchall()


def one(sql, params=None):
    with conn() as c:
        return c.execute(sql, params or ()).fetchone()


def run(sql, params=None):
    with conn() as c:
        cur = c.execute(sql, params or ())
        try:
            return cur.fetchone()
        except psycopg.ProgrammingError:
            return None


def J(v):
    return Jsonb(v)


def jsonable(rows):
    return json.loads(json.dumps(rows, default=str))
