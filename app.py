from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Tuple, Optional

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    session,
    flash,
    send_from_directory,
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

import clips  # clipspy


# =========================================================
# CONFIGURACIÓN GENERAL
# =========================================================

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "escuela.db"
UPLOAD_FOLDER = BASE_DIR / "uploads"
UPLOAD_FOLDER.mkdir(exist_ok=True)

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "pdf"}

app = Flask(__name__)
app.secret_key = "clave_super_secreta_para_la_upea"
app.config["UPLOAD_FOLDER"] = str(UPLOAD_FOLDER)


# =========================================================
# BASE DE DATOS
# =========================================================

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    # Usuarios
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'student', -- 'admin' o 'student'
            created_at TEXT NOT NULL
        )
        """
    )

    # Inscripciones
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS inscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            full_name TEXT NOT NULL,
            ci TEXT,
            ci_exp TEXT,
            birth_date TEXT,
            address TEXT,
            phone TEXT,
            email TEXT,
            ue_origin TEXT,
            career TEXT,
            turno TEXT,
            gestion TEXT,
            modalidad TEXT,          -- examen / preuniversitario / directo
            documentos TEXT,         -- si / no
            deposito TEXT,           -- si / no
            nota REAL,               -- examen/bachiller
            ingreso TEXT,            -- si / no
            inscripcion TEXT,        -- si / no
            estado_academico TEXT,   -- APROBADO / REPROBADO
            foto_carnet TEXT,
            foto_deposito TEXT,
            foto_certificado TEXT,   -- certificado para ingreso directo
            created_at TEXT NOT NULL
        )
        """
    )

    # Super admin
    cur.execute("SELECT id FROM users WHERE username = ?", ("admin",))
    admin = cur.fetchone()
    if admin is None:
        password_hash = generate_password_hash("admin123")
        cur.execute(
            """
            INSERT INTO users (name, username, password_hash, role, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("Super Administrador", "admin", password_hash, "admin", datetime.now().isoformat()),
        )
        print(">> SUPER ADMIN creado: usuario='admin', contraseña='admin123'")

    conn.commit()
    conn.close()


# =========================================================
# SISTEMA EXPERTO + LÓGICA DE NEGOCIO
# =========================================================

def crear_entorno_clips() -> clips.Environment:
    env = clips.Environment()
    env.clear()

    plantilla_modalidad = """
    (deftemplate modalidad
        (slot examen)
        (slot preuniversitario)
        (slot directo)
    )
    """

    plantilla_requisitos = """
    (deftemplate requisitos
        (slot documentos)
        (slot deposito)
        (slot inscripcion)
    )
    """

    regla1 = """
    (defrule regla1
        (modalidad (examen ?e) (preuniversitario ?p) (directo ?d))
        (test (or (eq ?e si) (eq ?p si) (eq ?d si)))
        =>
        (assert (ingreso si))
    )
    """

    regla2 = """
    (defrule regla2
        (modalidad (examen no) (preuniversitario no) (directo no))
        =>
        (assert (ingreso no))
    )
    """

    regla3 = """
    (defrule regla3
        ?r <- (requisitos (documentos si) (deposito si) (inscripcion ?i))
        (ingreso si)
        =>
        (modify ?r (inscripcion si))
        (halt)
    )
    """

    regla4 = """
    (defrule regla4
        ?r <- (requisitos (documentos ?doc) (deposito ?dep) (inscripcion ?i))
        (ingreso ?in)
        (test (or (eq ?doc no) (eq ?dep no) (eq ?in no)))
        =>
        (modify ?r (inscripcion no))
        (halt)
    )
    """

    env.build(plantilla_modalidad)
    env.build(plantilla_requisitos)
    env.build(regla1)
    env.build(regla2)
    env.build(regla3)
    env.build(regla4)

    return env


def evaluar_inscripcion(
    modalidad: str,
    documentos: str,
    deposito: str,
    nota_final: float,
    tiene_certificado: bool,
) -> Tuple[str, str]:
    """
    DEVUELVE: (ingreso, inscripcion) en 'si' / 'no'

    - INGRESO DIRECTO:
        ✔ NO usa nota
        ✔ Solo requiere documentos = 'si' y deposito = 'si'
        (el certificado es solo respaldo, no condiciona el cálculo)

    - EXAMEN / PREUNIVERSITARIO:
        Usa CLIPS + reglas:
          * nota < 51 -> no ingresa, no inscribe
          * documentos = no o deposito = no -> no ingresa, no inscribe
          * resto: se decide con CLIPS y luego se refuerzan las condiciones de arriba.
    """

    # 💡 CASO ESPECIAL: INGRESO DIRECTO
    if modalidad == "directo":
        if documentos == "si" and deposito == "si":
            # Cumple requisitos administrativos → ingresa e inscribe
            return "si", "si"
        else:
            # Falta documento o depósito → no ingresa ni se inscribe
            return "no", "no"

    # 💡 Para EXAMEN / PREUNIVERSITARIO usamos CLIPS
    env = crear_entorno_clips()

    examen = "si" if modalidad == "examen" else "no"
    pre = "si" if modalidad == "preuniversitario" else "no"
    directo = "no"

    env.assert_string(
        f"(modalidad (examen {examen}) (preuniversitario {pre}) (directo {directo}))"
    )
    env.assert_string(
        f"(requisitos (documentos {documentos}) (deposito {deposito}) (inscripcion no))"
    )

    env.run()

    ingreso = "no"
    inscripcion = "no"

    for fact in env.facts():
        texto = str(fact)
        if "(ingreso si)" in texto:
            ingreso = "si"
        if "(requisitos" in texto and "inscripcion si" in texto:
            inscripcion = "si"
        if "(requisitos" in texto and "inscripcion no" in texto:
            inscripcion = "no"

    # REGLAS FINALES SEGÚN UPEA (para examen / preuni)
    if nota_final < 51 or documentos != "si" or deposito != "si":
        ingreso = "no"
        inscripcion = "no"

    return ingreso, inscripcion


def evaluar_aprobacion(modalidad: str, nota_final: float, ingreso: str) -> str:
    """
    - Para EXAMEN / PREUNIVERSITARIO:
        * nota >= 51 -> APROBADO
        * nota < 51  -> REPROBADO

    - Para INGRESO DIRECTO:
        * si ingreso == 'si' -> APROBADO
        * si ingreso == 'no' -> REPROBADO
    """
    if modalidad == "directo":
        return "APROBADO" if ingreso == "si" else "REPROBADO"
    else:
        return "APROBADO" if nota_final >= 51 else "REPROBADO"


# =========================================================
# UTILIDADES
# =========================================================

def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_file(field_name: str) -> Optional[str]:
    file = request.files.get(field_name)
    if not file or file.filename == "":
        return None
    if not allowed_file(file.filename):
        return None
    filename = secure_filename(file.filename)
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    final_name = f"{timestamp}_{filename}"
    path = UPLOAD_FOLDER / final_name
    file.save(path)
    return final_name


def login_required(f):
    from functools import wraps

    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("landing"))
        return f(*args, **kwargs)

    return wrapper


def admin_required(f):
    from functools import wraps

    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            flash("Acceso restringido a administradores.", "warning")
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)

    return wrapper


# =========================================================
# AUTENTICACIÓN
# =========================================================

@app.route("/", methods=["GET"])
def landing():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("landing.html")


@app.route("/login", methods=["POST"])
def login():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE username = ?", (username,))
    user = cur.fetchone()
    conn.close()

    if user and check_password_hash(user["password_hash"], password):
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session["name"] = user["name"]
        session["role"] = user["role"]
        flash(f"Bienvenido, {user['name']}!", "success")
        return redirect(url_for("dashboard"))
    else:
        flash("Usuario o contraseña incorrectos.", "danger")
        return redirect(url_for("landing"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        if not name or not username or not password:
            flash("Todos los campos son obligatorios.", "warning")
            return redirect(url_for("register"))

        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                """
                INSERT INTO users (name, username, password_hash, role, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    name,
                    username,
                    generate_password_hash(password),
                    "student",
                    datetime.now().isoformat(),
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            flash("El nombre de usuario ya existe.", "danger")
            conn.close()
            return redirect(url_for("register"))
        conn.close()

        flash("Registro exitoso. Ahora puedes iniciar sesión.", "success")
        return redirect(url_for("landing"))

    return render_template("register.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("landing"))


# =========================================================
# DASHBOARD
# =========================================================

@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html")


# =========================================================
# INSCRIPCIONES
# =========================================================

@app.route("/inscripcion/nueva", methods=["GET", "POST"])
@login_required
def nueva_inscripcion():
    if request.method == "POST":
        user_id = session.get("user_id")

        # Datos personales
        full_name = request.form.get("full_name", "").strip()
        ci = request.form.get("ci", "").strip()
        ci_exp = request.form.get("ci_exp", "").strip()
        birth_date = request.form.get("birth_date", "").strip()
        address = request.form.get("address", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip()
        ue_origin = request.form.get("ue_origin", "").strip()

        # Datos académicos
        career = request.form.get("career", "").strip()
        turno = request.form.get("turno", "").strip()
        gestion = request.form.get("gestion", "").strip()

        modalidad = request.form.get("modalidad")
        documentos = request.form.get("documentos")
        deposito = request.form.get("deposito")

        if session.get("role") == "admin":
            nota_str = request.form.get("nota", "0").replace(",", ".")
            try:
                nota = float(nota_str)
            except ValueError:
                nota = 0.0
        else:
            nota = 0.0

        # Archivos
        foto_carnet = save_file("foto_carnet")
        foto_deposito = save_file("foto_deposito")
        foto_certificado = save_file("foto_certificado")

        tiene_certificado = bool(foto_certificado)

        ingreso, inscripcion_res = evaluar_inscripcion(
            modalidad, documentos, deposito, nota, tiene_certificado
        )
        estado_academico = evaluar_aprobacion(modalidad, nota, ingreso)

        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO inscriptions (
                user_id,
                full_name, ci, ci_exp, birth_date,
                address, phone, email,
                ue_origin, career, turno, gestion,
                modalidad, documentos, deposito, nota,
                ingreso, inscripcion, estado_academico,
                foto_carnet, foto_deposito, foto_certificado, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                full_name, ci, ci_exp, birth_date,
                address, phone, email,
                ue_origin, career, turno, gestion,
                modalidad, documentos, deposito, nota,
                ingreso, inscripcion_res, estado_academico,
                foto_carnet, foto_deposito, foto_certificado, datetime.now().isoformat(),
            ),
        )
        conn.commit()
        conn.close()

        flash("Inscripción registrada correctamente.", "success")
        return redirect(url_for("dashboard"))

    return render_template("inscripcion_form.html")


@app.route("/inscripciones")
@login_required
def lista_inscripciones():
    """
    Todos (admin y estudiantes) ven todas las inscripciones.
    Admin tiene acciones de editar/eliminar.
    """
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM inscriptions ORDER BY datetime(created_at) DESC"
    )
    rows = cur.fetchall()
    conn.close()
    return render_template("inscripciones_list.html", inscripciones=rows)


@app.route("/inscripcion/<int:ins_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_inscripcion(ins_id: int):
    conn = get_db()
    cur = conn.cursor()

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        ci = request.form.get("ci", "").strip()
        ci_exp = request.form.get("ci_exp", "").strip()
        birth_date = request.form.get("birth_date", "").strip()
        address = request.form.get("address", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip()
        ue_origin = request.form.get("ue_origin", "").strip()
        career = request.form.get("career", "").strip()
        turno = request.form.get("turno", "").strip()
        gestion = request.form.get("gestion", "").strip()

        modalidad = request.form.get("modalidad")
        documentos = request.form.get("documentos")
        deposito = request.form.get("deposito")
        nota_str = request.form.get("nota", "0").replace(",", ".")

        try:
            nota = float(nota_str)
        except ValueError:
            nota = 0.0

        foto_carnet = save_file("foto_carnet") or request.form.get("foto_carnet_actual")
        foto_deposito = save_file("foto_deposito") or request.form.get("foto_deposito_actual")
        foto_certificado = save_file("foto_certificado") or request.form.get("foto_certificado_actual")

        tiene_certificado = bool(foto_certificado)

        ingreso, inscripcion_res = evaluar_inscripcion(
            modalidad, documentos, deposito, nota, tiene_certificado
        )
        estado_academico = evaluar_aprobacion(modalidad, nota, ingreso)

        cur.execute(
            """
            UPDATE inscriptions
            SET full_name = ?, ci = ?, ci_exp = ?, birth_date = ?,
                address = ?, phone = ?, email = ?,
                ue_origin = ?, career = ?, turno = ?, gestion = ?,
                modalidad = ?, documentos = ?, deposito = ?, nota = ?,
                ingreso = ?, inscripcion = ?, estado_academico = ?,
                foto_carnet = ?, foto_deposito = ?, foto_certificado = ?
            WHERE id = ?
            """,
            (
                full_name, ci, ci_exp, birth_date,
                address, phone, email,
                ue_origin, career, turno, gestion,
                modalidad, documentos, deposito, nota,
                ingreso, inscripcion_res, estado_academico,
                foto_carnet, foto_deposito, foto_certificado, ins_id,
            ),
        )
        conn.commit()
        conn.close()

        flash("Inscripción actualizada correctamente.", "success")
        return redirect(url_for("lista_inscripciones"))

    cur.execute("SELECT * FROM inscriptions WHERE id = ?", (ins_id,))
    ins = cur.fetchone()
    conn.close()
    if not ins:
        flash("Inscripción no encontrada.", "danger")
        return redirect(url_for("lista_inscripciones"))

    return render_template("inscripcion_form.html", inscripcion=ins)


@app.route("/inscripcion/<int:ins_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_inscripcion(ins_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM inscriptions WHERE id = ?", (ins_id,))
    conn.commit()
    conn.close()
    flash("Inscripción eliminada.", "info")
    return redirect(url_for("lista_inscripciones"))


@app.route("/uploads/<path:filename>")
@login_required
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


# =========================================================
# USUARIOS (ADMIN)
# =========================================================

@app.route("/usuarios", methods=["GET", "POST"])
@login_required
@admin_required
def gestionar_usuarios():
    conn = get_db()
    cur = conn.cursor()

    # Cambiar solo el ROL desde la tabla
    if request.method == "POST":
        user_id = request.form.get("user_id")
        role = request.form.get("role")

        if user_id and role in ("admin", "student"):
            # No permitir cambiar el rol del SUPER ADMIN
            cur.execute("SELECT username FROM users WHERE id = ?", (user_id,))
            u = cur.fetchone()
            if u and u["username"] == "admin" and role != "admin":
                flash("No se puede cambiar el rol del SUPER ADMIN (admin).", "warning")
            else:
                cur.execute(
                    "UPDATE users SET role = ? WHERE id = ?",
                    (role, user_id),
                )
                conn.commit()
                flash("Rol actualizado correctamente.", "success")

    cur.execute(
        "SELECT id, name, username, role, created_at FROM users ORDER BY id ASC"
    )
    users = cur.fetchall()
    conn.close()
    return render_template("usuarios.html", users=users)


@app.route("/usuario/<int:user_id>/editar", methods=["GET", "POST"])
@login_required
@admin_required
def editar_usuario(user_id: int):
    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    user = cur.fetchone()

    if not user:
        conn.close()
        flash("Usuario no encontrado.", "danger")
        return redirect(url_for("gestionar_usuarios"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        username = request.form.get("username", "").strip()
        role = request.form.get("role")
        new_password = request.form.get("password", "").strip()

        if not name or not username:
            flash("Nombre y usuario son obligatorios.", "warning")
            conn.close()
            return redirect(url_for("editar_usuario", user_id=user_id))

        # Proteger SUPER ADMIN
        if user["username"] == "admin":
            username = "admin"
            role = "admin"

        cur.execute(
            """
            UPDATE users
            SET name = ?, username = ?, role = ?
            WHERE id = ?
            """,
            (name, username, role, user_id),
        )

        if new_password:
            password_hash = generate_password_hash(new_password)
            cur.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (password_hash, user_id),
            )

        conn.commit()
        conn.close()
        flash("Usuario actualizado correctamente.", "success")
        return redirect(url_for("gestionar_usuarios"))

    conn.close()
    return render_template("usuario_edit.html", user=user)


@app.route("/usuario/<int:user_id>/eliminar", methods=["POST"])
@login_required
@admin_required
def eliminar_usuario(user_id: int):
    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    user = cur.fetchone()

    if not user:
        conn.close()
        flash("Usuario no encontrado.", "danger")
        return redirect(url_for("gestionar_usuarios"))

    if user["username"] == "admin":
        conn.close()
        flash("No se puede eliminar al SUPER ADMIN (admin).", "warning")
        return redirect(url_for("gestionar_usuarios"))

    cur.execute("DELETE FROM inscriptions WHERE user_id = ?", (user_id,))
    cur.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()

    if session.get("user_id") == user_id:
        session.clear()
        flash("Tu usuario fue eliminado. Sesión cerrada.", "info")
        return redirect(url_for("landing"))

    flash("Usuario eliminado correctamente.", "info")
    return redirect(url_for("gestionar_usuarios"))


# =========================================================
# LISTAS DE INGRESO (ADMIN) CON PESTAÑAS
# =========================================================

@app.route("/listas_ingreso")
@login_required
@admin_required
def listas_ingreso():
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id,
               full_name, ue_origin, career, turno, gestion,
               modalidad, documentos, deposito, nota,
               ingreso, inscripcion, estado_academico, created_at
        FROM inscriptions
        ORDER BY datetime(created_at) DESC
        """
    )
    rows = cur.fetchall()
    conn.close()

    stats = {
        "examen": {"total": 0, "ingresan": 0},
        "preuniversitario": {"total": 0, "ingresan": 0},
        "directo": {"total": 0, "ingresan": 0},
    }
    for r in rows:
        mod = r["modalidad"]
        if mod in stats:
            stats[mod]["total"] += 1
            if r["ingreso"] == "si":
                stats[mod]["ingresan"] += 1

    return render_template("listas_ingreso.html", inscripciones=rows, stats=stats)


# =========================================================
# MAIN
# =========================================================

if __name__ == "__main__":
    init_db()
    app.run(debug=True)
