import argparse
import hmac
import os
import re
import secrets
import sqlite3
from decimal import Decimal
from functools import wraps
from getpass import getpass
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import qrcode
from flask import (
    Flask, abort, g, redirect, render_template, request, send_file, session, url_for,
)


ROOT = Path(__file__).resolve().parent
QR_ADDRESS_ERROR = "Укажите корректный адрес меню, начинающийся с http:// или https://."
app = Flask(__name__)
app.config.update(
    DATABASE=ROOT / "cafe.sqlite3",
    ADMIN_PASSWORD=os.environ.get("CAFE_ADMIN_PASSWORD"),
    SECRET_KEY=secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
)


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    get_db().executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))


@app.template_global()
def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(24)
    return session["csrf_token"]


@app.before_request
def check_form_token():
    if request.method == "POST":
        token = session.get("csrf_token")
        if not token or request.form.get("csrf_token") != token:
            abort(400, "Обновите страницу и отправьте форму ещё раз.")


@app.template_filter("rubles")
def rubles(kopecks):
    whole, fraction = divmod(kopecks, 100)
    return f"{whole},{fraction:02d}" if fraction else str(whole)


def get_categories():
    return get_db().execute("SELECT id, name FROM categories ORDER BY id").fetchall()


def find_category(categories, value):
    return next((row for row in categories if str(row["id"]) == value), None)


@app.get("/")
@app.get("/menu")
def menu():
    categories = get_categories()
    choice = request.args.get("category")
    if choice is None:
        selected = categories[0] if categories else None
    else:
        selected = find_category(categories, choice)
        if selected is None:
            abort(404)

    dishes = []
    if selected:
        dishes = get_db().execute(
            """SELECT dishes.id, dishes.name, dishes.description, dishes.price,
                      dish_stop_list.dish_id IS NOT NULL AS unavailable
               FROM dishes LEFT JOIN dish_stop_list ON dish_stop_list.dish_id = dishes.id
               WHERE dishes.category_id = ? ORDER BY dishes.id""",
            (selected["id"],),
        ).fetchall()

    return render_template("menu.html", categories=categories, selected=selected, dishes=dishes)


@app.get("/menu/dishes/<int:dish_id>")
def public_dish(dish_id):
    dish = get_db().execute(
        """SELECT dishes.*, categories.name AS category,
                  dish_stop_list.dish_id IS NOT NULL AS unavailable
           FROM dishes JOIN categories ON categories.id = dishes.category_id
           LEFT JOIN dish_stop_list ON dish_stop_list.dish_id = dishes.id
           WHERE dishes.id = ?""",
        (dish_id,),
    ).fetchone()
    if dish is None:
        abort(404)
    return render_template("dish.html", dish=dish)


def menu_address():
    base = os.environ.get("CAFE_PUBLIC_URL", request.host_url).strip().rstrip("/")
    if re.search(r"[\s\\?#\x00-\x1f\x7f]", base):
        return None
    try:
        address = urlsplit(base)
        hostname = address.hostname
        if address.port == 0:
            return None
        if hostname and not address.netloc.startswith("["):
            labels = hostname.rstrip(".").encode("idna").decode("ascii").split(".")
            if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in labels):
                return None
    except ValueError:
        return None
    if address.scheme not in ("http", "https") or not hostname or address.username is not None:
        return None
    return base + url_for("menu")


@app.get("/menu-qr.png")
def menu_qr():
    address = menu_address()
    if address is None:
        abort(400, QR_ADDRESS_ERROR)
    png = BytesIO()
    qrcode.make(address).save(png, format="PNG")
    png.seek(0)
    return send_file(png, mimetype="image/png", download_name="cafe-menu-qr.png")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("is_admin"):
        return redirect(url_for("admin"))

    error = None
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "").encode("utf-8")
        expected = (app.config["ADMIN_PASSWORD"] or "").encode("utf-8")
        if username == "admin" and expected and hmac.compare_digest(password, expected):
            session.clear()
            session["is_admin"] = True
            return redirect(url_for("admin"))
        error = "Неверный логин или пароль."

    return render_template("login.html", error=error)


def admin_required(view):
    @wraps(view)
    def protected_view(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return protected_view


@app.post("/logout")
@admin_required
def logout():
    session.clear()
    return redirect(url_for("menu"))


@app.get("/admin")
@admin_required
def admin():
    dishes = get_db().execute(
        """SELECT dishes.id, dishes.name, dishes.price, categories.name AS category,
                  dish_stop_list.dish_id IS NOT NULL AS unavailable
           FROM dishes JOIN categories ON categories.id = dishes.category_id
           LEFT JOIN dish_stop_list ON dish_stop_list.dish_id = dishes.id
           ORDER BY categories.id, dishes.id"""
    ).fetchall()
    return render_template(
        "admin.html", categories=get_categories(), dishes=dishes, menu_address=menu_address(),
        qr_error=QR_ADDRESS_ERROR,
    )


@app.post("/admin/dishes/<int:dish_id>/availability")
@admin_required
def dish_availability(dish_id):
    db = get_db()
    unavailable = request.form.get("unavailable")
    if unavailable not in ("0", "1"):
        abort(400)
    with db:
        if db.execute("SELECT id FROM dishes WHERE id = ?", (dish_id,)).fetchone() is None:
            abort(404)
        if unavailable == "1":
            db.execute("INSERT OR IGNORE INTO dish_stop_list (dish_id) VALUES (?)", (dish_id,))
        else:
            db.execute("DELETE FROM dish_stop_list WHERE dish_id = ?", (dish_id,))
    return redirect(url_for("admin", _anchor="dish-" + str(dish_id)), code=303)


@app.route("/admin/categories/new", methods=["GET", "POST"])
@app.route("/admin/categories/<int:category_id>/edit", methods=["GET", "POST"])
@admin_required
def category_form(category_id=None):
    db = get_db()
    category = None
    if category_id is not None:
        category = find_category(get_categories(), str(category_id))
        if category is None:
            abort(404)

    name = category["name"] if category else ""
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            error = "Введите название категории."
        else:
            with db:
                if category_id is None:
                    db.execute("INSERT INTO categories (name) VALUES (?)", (name,))
                else:
                    db.execute("UPDATE categories SET name = ? WHERE id = ?", (name, category_id))
            return redirect(url_for("admin"))

    title = "Изменить категорию" if category else "Добавить категорию"
    return render_template("edit.html", title=title, name=name, error=error)


@app.route("/admin/dishes/new", methods=["GET", "POST"])
@app.route("/admin/dishes/<int:dish_id>/edit", methods=["GET", "POST"])
@admin_required
def dish_form(dish_id=None):
    db = get_db()
    dish = None
    if dish_id is not None:
        dish = db.execute("SELECT * FROM dishes WHERE id = ?", (dish_id,)).fetchone()
        if dish is None:
            abort(404)

    categories = get_categories()
    name = dish["name"] if dish else ""
    description = dish["description"] if dish else ""
    price = rubles(dish["price"]) if dish else ""
    selected = str(dish["category_id"]) if dish else ""
    error = None

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        price = request.form.get("price", "").strip()
        selected = request.form.get("category_id", "")
        category = find_category(categories, selected)

        if not name:
            error = "Введите название блюда."
        elif category is None:
            error = "Выберите категорию."
        elif not re.fullmatch(r"[0-9]{1,9}([,.][0-9]{1,2})?", price):
            error = "Укажите неотрицательную цену в рублях. Например, 190 или 190,50."
        else:
            kopecks = int(Decimal(price.replace(",", ".")) * 100)
            values = (name, description, kopecks, category["id"])
            with db:
                if dish_id is None:
                    db.execute(
                        "INSERT INTO dishes (name, description, price, category_id) VALUES (?, ?, ?, ?)",
                        values,
                    )
                else:
                    db.execute(
                        "UPDATE dishes SET name = ?, description = ?, price = ?, category_id = ? WHERE id = ?",
                        (*values, dish_id),
                    )
            return redirect(url_for("admin"))

    title = "Изменить блюдо" if dish else "Добавить блюдо"
    return render_template(
        "edit.html", title=title, name=name, error=error, is_dish=True,
        description=description, price=price, categories=categories, selected=selected,
    )


@app.errorhandler(400)
@app.errorhandler(404)
def error_page(error):
    if error.code == 404:
        return render_template(
            "error.html", title="Страница не найдена",
            message="Проверьте ссылку из QR-кода или откройте меню заново.",
        ), 404
    return render_template("error.html", title="Не удалось открыть страницу", message=error.description), 400


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Запустить QR-меню кафе")
    parser.add_argument("--lan", action="store_true", help="Открыть доступ в локальной сети")
    options = parser.parse_args()

    if not app.config["ADMIN_PASSWORD"]:
        config_password = getpass("Придумайте пароль для администратора: ")
        if not config_password.strip():
            raise SystemExit("Пароль не может быть пустым.")
        app.config["ADMIN_PASSWORD"] = config_password

    with app.app_context():
        init_db()

    app.run(host="0.0.0.0" if options.lan else "127.0.0.1", port=8000)
