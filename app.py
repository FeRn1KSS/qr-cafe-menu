import argparse
import csv
import hmac
import os
import re
import secrets
import sqlite3
from datetime import date
from decimal import Decimal
from functools import wraps
from getpass import getpass
from io import BytesIO, StringIO
from pathlib import Path
from urllib.parse import urlsplit

import qrcode
from flask import (
    Flask, Response, abort, g, redirect, render_template, request, send_file, session, url_for,
)
from PIL import Image, ImageOps


ROOT = Path(__file__).resolve().parent
QR_ADDRESS_ERROR = "Укажите корректный адрес меню, начинающийся с http:// или https://."
DISH_QUERY = """
    SELECT dishes.*, categories.name AS category, dish_details.ingredients,
           dish_details.name_en, dish_details.description_en,
           dish_details.photo IS NOT NULL AS has_photo,
           dish_stop_list.dish_id IS NOT NULL AS unavailable
    FROM dishes JOIN categories ON categories.id = dishes.category_id
    LEFT JOIN dish_stop_list ON dish_stop_list.dish_id = dishes.id
    LEFT JOIN dish_details ON dish_details.dish_id = dishes.id
"""
app = Flask(__name__)
app.config.update(
    DATABASE=ROOT / "cafe.sqlite3",
    ADMIN_PASSWORD=os.environ.get("CAFE_ADMIN_PASSWORD"),
    SECRET_KEY=secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
    MAX_CONTENT_LENGTH=7 * 1024 * 1024,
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


def parse_price(value):
    if not re.fullmatch(r"[0-9]{1,9}([,.][0-9]{1,2})?", value):
        return None
    return int(Decimal(value.replace(",", ".")) * 100)


def prepare_photo(file):
    with Image.open(file.stream) as image:
        image_format = image.format
        if image_format not in ("JPEG", "PNG") or image.width * image.height > 15_000_000:
            raise ValueError("Invalid photo")
        resized = ImageOps.exif_transpose(image)
        resized.thumbnail((1200, 1000))
        data = BytesIO()
        resized.convert("RGB" if image_format == "JPEG" else "RGBA").save(data, format=image_format)
    return data.getvalue(), "image/jpeg" if image_format == "JPEG" else "image/png"


def get_categories():
    return get_db().execute("SELECT id, name FROM categories ORDER BY id").fetchall()


def find_category(categories, value):
    return next((row for row in categories if str(row["id"]) == value), None)


def find_dish(dish_id):
    dish = get_db().execute(DISH_QUERY + " WHERE dishes.id = ?", (dish_id,)).fetchone()
    if dish is None:
        abort(404)
    return dish


def get_contact():
    return get_db().execute("SELECT address, phone, hours FROM cafe_contact WHERE id = 1").fetchone()


def menu_language():
    return "en" if request.args.get("lang") == "en" else "ru"


def record_view(dish_id=None):
    if request.method != "GET":
        return
    db = get_db()
    today = date.today().isoformat()
    with db:
        if dish_id is None:
            db.execute(
                """INSERT INTO menu_views (day, views) VALUES (?, 1)
                   ON CONFLICT(day) DO UPDATE SET views = views + 1""",
                (today,),
            )
        else:
            db.execute(
                """INSERT INTO dish_views (dish_id, day, views) VALUES (?, ?, 1)
                   ON CONFLICT(dish_id, day) DO UPDATE SET views = views + 1""",
                (dish_id, today),
            )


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
    lang = menu_language()
    search = request.args.get("q", "").strip()
    if search:
        needle = search.casefold()
        dishes = [
            dish for dish in get_db().execute(DISH_QUERY + " ORDER BY dishes.id")
            if needle in ((dish["name_en"] if lang == "en" else None) or dish["name"]).casefold()
        ]
    elif selected:
        dishes = get_db().execute(
            DISH_QUERY + " WHERE dishes.category_id = ? ORDER BY dishes.id",
            (selected["id"],),
        ).fetchall()

    record_view()
    return render_template("menu.html", categories=categories, selected=selected, dishes=dishes,
                           lang=lang, search=search, contact=get_contact())


@app.get("/menu/dishes/<int:dish_id>")
def public_dish(dish_id):
    dish = find_dish(dish_id)
    options = get_db().execute(
        "SELECT name, price FROM modifiers WHERE dish_id = ? ORDER BY id",
        (dish_id,),
    ).fetchall()
    record_view(dish_id)
    return render_template("dish.html", dish=dish, options=options, lang=menu_language())


@app.get("/menu/dishes/<int:dish_id>/photo")
def dish_photo(dish_id):
    photo = get_db().execute("SELECT photo, photo_type FROM dish_details WHERE dish_id = ?", (dish_id,)).fetchone()
    if photo is None or photo["photo"] is None:
        abort(404)
    return Response(photo["photo"], mimetype=photo["photo_type"],
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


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
    dish = find_dish(dish_id) if dish_id is not None else None
    categories = get_categories()
    name = dish["name"] if dish else ""
    description = dish["description"] if dish else ""
    price = rubles(dish["price"]) if dish else ""
    selected = str(dish["category_id"]) if dish else ""
    fields = ("ingredients", "name_en", "description_en")
    details = {key: (dish[key] or "") if dish else "" for key in fields}
    error = None

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        price = request.form.get("price", "").strip()
        selected = request.form.get("category_id", "")
        category = find_category(categories, selected)
        details = {key: request.form.get(key, "").strip() for key in fields}
        upload = request.files.get("photo")
        photo = None
        kopecks = parse_price(price)

        if not name:
            error = "Введите название блюда."
        elif category is None:
            error = "Выберите категорию."
        elif kopecks is None:
            error = "Укажите неотрицательную цену в рублях. Например, 190 или 190,50."
        elif upload and upload.filename:
            try:
                photo = prepare_photo(upload)
            except (OSError, ValueError, Image.DecompressionBombError):
                error = "Не удалось загрузить фото. Выберите действительное изображение JPG или PNG."
        if not error:
            values = (name, description, kopecks, category["id"])
            with db:
                if dish_id is None:
                    dish_id = db.execute(
                        "INSERT INTO dishes (name, description, price, category_id) VALUES (?, ?, ?, ?)",
                        values,
                    ).lastrowid
                else:
                    updated = db.execute(
                        "UPDATE dishes SET name = ?, description = ?, price = ?, category_id = ? WHERE id = ?",
                        (*values, dish_id),
                    )
                    if not updated.rowcount:
                        abort(404)
                db.execute(
                    """INSERT INTO dish_details (dish_id, ingredients, name_en, description_en)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(dish_id) DO UPDATE SET ingredients = excluded.ingredients,
                           name_en = excluded.name_en, description_en = excluded.description_en""",
                    (dish_id, *details.values()),
                )
                if photo:
                    db.execute("UPDATE dish_details SET photo = ?, photo_type = ? WHERE dish_id = ?", (*photo, dish_id))
            return redirect(url_for("admin"))

    title = "Изменить блюдо" if dish else "Добавить блюдо"
    return render_template(
        "edit.html", title=title, name=name, error=error, is_dish=True,
        description=description, price=price, categories=categories, selected=selected,
        dish=dish, details=details,
    )


@app.route("/admin/dishes/<int:dish_id>/delete", methods=["GET", "POST"])
@admin_required
def dish_delete(dish_id):
    dish = find_dish(dish_id)
    if request.method == "POST":
        db = get_db()
        with db:
            db.execute("DELETE FROM dishes WHERE id = ?", (dish_id,))
        return redirect(url_for("admin"), code=303)
    return render_template("delete.html", dish=dish)


@app.route("/admin/dishes/<int:dish_id>/modifiers", methods=["GET", "POST"])
@app.route("/admin/dishes/<int:dish_id>/modifiers/<int:modifier_id>", methods=["GET", "POST"])
@admin_required
def modifiers(dish_id, modifier_id=None):
    db = get_db()
    dish = find_dish(dish_id)
    options = db.execute("SELECT id, name, price FROM modifiers WHERE dish_id = ? ORDER BY id", (dish_id,)).fetchall()
    selected = None
    if modifier_id is not None:
        selected = next((option for option in options if option["id"] == modifier_id), None)
        if selected is None:
            abort(404)

    name = selected["name"] if selected else ""
    price = rubles(selected["price"]) if selected else ""
    error = None
    if request.method == "POST":
        if selected and request.form.get("action") == "delete":
            with db:
                db.execute("DELETE FROM modifiers WHERE id = ? AND dish_id = ?", (modifier_id, dish_id))
            return redirect(url_for("modifiers", dish_id=dish_id), code=303)
        name = request.form.get("name", "").strip()
        price = request.form.get("price", "").strip()
        cost = parse_price(price)
        if not name or cost is None:
            error = "Введите название и неотрицательную доплату."
        else:
            with db:
                if selected:
                    db.execute("UPDATE modifiers SET name = ?, price = ? WHERE id = ? AND dish_id = ?",
                               (name, cost, modifier_id, dish_id))
                else:
                    db.execute("INSERT INTO modifiers (dish_id, name, price) VALUES (?, ?, ?)", (dish_id, name, cost))
            return redirect(url_for("modifiers", dish_id=dish_id), code=303)
    return render_template("modifiers.html", dish=dish, options=options, selected=selected,
                           name=name, price=price, error=error)


@app.route("/admin/contact", methods=["GET", "POST"])
@admin_required
def contact_form():
    if request.method == "POST":
        entries = [request.form.get(key, "").strip() for key in ("address", "phone", "hours")]
        db = get_db()
        with db:
            db.execute(
                """INSERT INTO cafe_contact (id, address, phone, hours) VALUES (1, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET address = excluded.address,
                       phone = excluded.phone, hours = excluded.hours""", entries,
            )
        return redirect(url_for("admin"), code=303)
    return render_template("contact.html", contact=get_contact())


def stats_period():
    start = request.args.get("start", "")
    end = request.args.get("end", "")
    try:
        for value in (start, end):
            if value and date.fromisoformat(value).isoformat() != value:
                raise ValueError
    except ValueError:
        return start, end, "Укажите даты в формате ГГГГ-ММ-ДД."
    if start and end and start > end:
        return start, end, "Начальная дата позже конечной. Фильтр не применён."
    return start, end, None


def get_stats(start, end):
    db = get_db()
    params = (start or "0000-01-01", end or "9999-12-31")
    total = db.execute("SELECT COALESCE(SUM(views), 0) FROM menu_views WHERE day BETWEEN ? AND ?", params).fetchone()[0]
    dishes = db.execute(
        """SELECT dishes.name, COALESCE(SUM(dish_views.views), 0) AS views
           FROM dishes LEFT JOIN dish_views ON dishes.id = dish_views.dish_id
               AND dish_views.day BETWEEN ? AND ?
           GROUP BY dishes.id ORDER BY dishes.id""", params,
    ).fetchall()
    return total, dishes


@app.get("/admin/stats")
@admin_required
def stats():
    start, end, error = stats_period()
    total, dishes = get_stats("", "") if error else get_stats(start, end)
    return render_template("stats.html", start=start, end=end, total=total, dishes=dishes, error=error)


@app.get("/admin/stats.csv")
@admin_required
def stats_csv():
    start, end, error = stats_period()
    if error:
        abort(400, error)
    _, dishes = get_stats(start, end)
    content = StringIO()
    rows = csv.writer(content)
    rows.writerow(("Блюдо", "Просмотры"))
    for dish in dishes:
        name = dish["name"]
        if name.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
            name = "'" + name
        rows.writerow((name, dish["views"]))
    return send_file(BytesIO(content.getvalue().encode("utf-8-sig")), mimetype="text/csv",
                     as_attachment=True, download_name="cafe-views.csv")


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
