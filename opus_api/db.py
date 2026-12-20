# database.py

import os
import mysql.connector
from flask import g


def connect_kwargs():
    """Single source of DB connect kwargs (TiDB Cloud: port 4000, TLS required). Reads env at call time."""
    kw = dict(
        host=os.environ['MYSQL_HOST'],
        port=int(os.environ.get('MYSQL_PORT', 4000)),
        user=os.environ['MYSQL_USER'],
        password=os.environ['MYSQL_PASSWORD'],
        database=os.environ['MYSQL_DATABASE'],
    )
    ca = os.environ.get('MYSQL_SSL_CA')
    if ca:
        kw.update(ssl_ca=ca, ssl_verify_identity=True)
    else:
        kw.update(ssl_disabled=False)
    return kw

def get_db():
    """
    Establishes a database connection and stores it in Flask's 'g' object.
    If a connection already exists for the current request, it reuses it.
    """
    if 'db' not in g:
        g.db = mysql.connector.connect(**connect_kwargs(), use_pure=True)
    return g.db

def close_db(e=None):
    """
    Closes the database connection at the end of the request.
    """
    db = g.pop('db', None)
    if db is not None:
        db.close()

def init_app(app):
    """
    Registers the close_db function to be called after each request.
    """
    app.teardown_appcontext(close_db)

def get_cursor(dictionary=False):
    """
    Gets a database cursor.
    Args:
        dictionary (bool): If True, returns a dictionary cursor.
    """
    db = get_db()
    return db.cursor(dictionary=dictionary)