import base64
import os
import secrets
import smtplib
from datetime import datetime
from email.message import EmailMessage
from functools import wraps

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from models import Child, Confirmation, Notification, PickupPerson, PickupRequest, User, db

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-guardiangate-secret-key")

# Uses DATABASE_URL if provided (e.g. Postgres/MySQL), otherwise local SQLite in instance/
database_url = os.environ.get("DATABASE_URL", "")
if database_url.startswith("postgres://"):
    database_url = database_url.replace("postgres://", "postgresql://", 1)

if database_url:
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
else:
    os.makedirs(app.instance_path, exist_ok=True)
    db_path = os.path.join(app.instance_path, "guardiangate.db")
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB max upload

db.init_app(app)

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def encode_photo_to_data_uri(file_storage) -> str | None:
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_file(file_storage.filename):
        return None
    ext = file_storage.filename.rsplit(".", 1)[1].lower()
    mime = "image/jpeg" if ext in {"jpg", "jpeg"} else f"image/{ext}"
    raw = file_storage.read()
    if not raw:
        return None
    b64 = base64.b64encode(raw).decode("utf-8")
    return f"data:{mime};base64,{b64}"


def send_optional_email(to_email: str, subject: str, body: str):
    """Optional free SMTP alert if SMTP_USER and SMTP_PASS env vars are configured."""
    smtp_host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMTP_USER", "")
    smtp_pass = os.environ.get("SMTP_PASS", "")
    if not smtp_user or not smtp_pass or not to_email:
        return
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = smtp_user
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP(smtp_host, smtp_port, timeout=5) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    except Exception:
        # Never block user actions if email sending isn't configured or times out
        pass


def create_notification(parent_id: int, request_id: int | None, message: str, email_subject: str | None = None):
    notif = Notification(parent_id=parent_id, request_id=request_id, message=message)
    db.session.add(notif)
    parent = db.session.get(User, parent_id)
    if parent and email_subject:
        send_optional_email(parent.email, email_subject, message)


def current_user() -> User | None:
    uid = session.get("user_id")
    if not uid:
        return None
    return db.session.get(User, uid)


def login_required(role: str | None = None):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                flash("Please log in first.", "warning")
                return redirect(url_for("login"))
            if role and user.role != role:
                flash("You do not have permission to access that page.", "error")
                return redirect(url_for("home"))
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def recompute_request_status(req: PickupRequest):
    """Enforces synopsis rule: missing confirmation or rejection is not confirmed/approved."""
    if req.status == "Completed":
        return
    conf = req.confirmation
    if not conf:
        req.status = "Waiting for Confirmation"
        return
    if conf.parent_status == "Rejected" or conf.person_status == "Rejected":
        req.status = "Rejected"
    elif conf.parent_status == "Confirmed" and conf.person_status == "Confirmed":
        req.status = "Confirmed"
    else:
        req.status = "Waiting for Confirmation"


with app.app_context():
    db.create_all()


@app.route("/")
def home():
    user = current_user()
    if not user:
        return redirect(url_for("login"))
    if user.role == "staff":
        return redirect(url_for("staff_dashboard"))
    return redirect(url_for("parent_dashboard"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "parent")

        if role not in {"parent", "staff"}:
            role = "parent"

        if not all([name, phone, email, password]):
            flash("All fields are required.", "error")
            return render_template("register.html")

        if User.query.filter_by(email=email).first():
            flash("An account with this email already exists.", "error")
            return render_template("register.html")

        user = User(name=name, phone=phone, email=email, role=role)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

        session["user_id"] = user.user_id
        flash(f"Welcome, {user.name}! Registered as {'School Staff' if role == 'staff' else 'Parent'}.", "success")
        return redirect(url_for("home"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(email=email).first()

        if not user or not user.check_password(password):
            flash("Invalid email or password.", "error")
            return render_template("login.html")

        session["user_id"] = user.user_id
        flash(f"Logged in as {user.name}.", "success")
        return redirect(url_for("home"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# ------------------ PARENT ROUTES ------------------


@app.route("/parent")
@login_required("parent")
def parent_dashboard():
    user = current_user()
    children = Child.query.filter_by(parent_id=user.user_id).order_by(Child.child_id.desc()).all()
    pickup_persons = (
        PickupPerson.query.filter_by(parent_id=user.user_id)
        .order_by(PickupPerson.person_id.desc())
        .all()
    )
    child_ids = [c.child_id for c in children]
    requests = (
        PickupRequest.query.filter(PickupRequest.child_id.in_(child_ids))
        .order_by(PickupRequest.request_date.desc())
        .all()
        if child_ids
        else []
    )
    notifications = (
        Notification.query.filter_by(parent_id=user.user_id)
        .order_by(Notification.created_at.desc())
        .all()
    )
    unread_count = sum(1 for n in notifications if not n.is_read)

    return render_template(
        "parent_dashboard.html",
        user=user,
        children=children,
        pickup_persons=pickup_persons,
        requests=requests,
        notifications=notifications,
        unread_count=unread_count,
    )


@app.route("/parent/children/add", methods=["POST"])
@login_required("parent")
def add_child():
    user = current_user()
    name = request.form.get("name", "").strip()
    age = request.form.get("age", type=int)
    class_name = request.form.get("class_name", "").strip()

    if not name or not age or not class_name:
        flash("Please enter child name, age, and class.", "error")
        return redirect(url_for("parent_dashboard"))

    child = Child(name=name, age=age, class_name=class_name, parent_id=user.user_id)
    db.session.add(child)
    db.session.commit()
    flash(f"Child '{name}' added.", "success")
    return redirect(url_for("parent_dashboard"))


@app.route("/parent/pickup-persons/add", methods=["POST"])
@login_required("parent")
def add_pickup_person():
    user = current_user()
    name = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()
    relationship_to_child = request.form.get("relationship", "Guardian").strip()
    photo_file = request.files.get("photo")

    if not name or not phone:
        flash("Pickup person name and phone are required.", "error")
        return redirect(url_for("parent_dashboard"))

    photo_data = encode_photo_to_data_uri(photo_file)
    if photo_file and photo_file.filename and not photo_data:
        flash("Photo must be PNG, JPG, JPEG, or WEBP (max 5 MB).", "error")
        return redirect(url_for("parent_dashboard"))

    person = PickupPerson(
        name=name,
        phone=phone,
        relationship_to_child=relationship_to_child or "Guardian",
        photo_data=photo_data,
        parent_id=user.user_id,
    )
    db.session.add(person)
    db.session.commit()
    flash(f"Authorized pickup person '{name}' saved.", "success")
    return redirect(url_for("parent_dashboard"))


@app.route("/parent/requests/create", methods=["POST"])
@login_required("parent")
def parent_create_request():
    user = current_user()
    child_id = request.form.get("child_id", type=int)
    person_id = request.form.get("person_id", type=int)

    child = Child.query.filter_by(child_id=child_id, parent_id=user.user_id).first()
    person = PickupPerson.query.filter_by(person_id=person_id, parent_id=user.user_id).first()

    if not child or not person:
        flash("Select a valid child and authorized pickup person.", "error")
        return redirect(url_for("parent_dashboard"))

    req = PickupRequest(
        child_id=child.child_id,
        person_id=person.person_id,
        initiated_by="parent",
        status="Waiting for Confirmation",
        gate_token=secrets.token_urlsafe(16),
    )
    db.session.add(req)
    db.session.flush()

    # Since the logged-in parent created the request, mark parent_status Confirmed
    conf = Confirmation(
        request_id=req.request_id,
        parent_status="Confirmed",
        person_status="Pending",
        confirmation_date=datetime.utcnow(),
    )
    db.session.add(conf)
    create_notification(
        parent_id=user.user_id,
        request_id=req.request_id,
        message=f"Pickup request created for {child.name} with {person.name}. Waiting for pickup person confirmation.",
    )
    db.session.commit()
    flash("Pickup request created! Share the Gate Confirmation link with the pickup person at arrival.", "success")
    return redirect(url_for("parent_dashboard"))


@app.route("/parent/requests/<int:request_id>/respond", methods=["POST"])
@login_required("parent")
def parent_respond_request(request_id: int):
    user = current_user()
    decision = request.form.get("decision")  # 'Confirmed' or 'Rejected'
    req = db.session.get(PickupRequest, request_id)

    if not req or req.child.parent_id != user.user_id:
        flash("Request not found.", "error")
        return redirect(url_for("parent_dashboard"))

    if req.status == "Completed":
        flash("Completed pickup requests cannot be changed.", "warning")
        return redirect(url_for("parent_dashboard"))

    if decision not in {"Confirmed", "Rejected"}:
        flash("Invalid choice.", "error")
        return redirect(url_for("parent_dashboard"))

    conf = req.confirmation or Confirmation(request_id=req.request_id)
    conf.parent_status = decision
    conf.confirmation_date = datetime.utcnow()
    db.session.add(conf)
    recompute_request_status(req)

    create_notification(
        parent_id=user.user_id,
        request_id=req.request_id,
        message=f"You marked pickup request #{req.request_id} for {req.child.name} as {decision}.",
    )
    db.session.commit()
    flash(f"Request #{req.request_id} updated ({decision}).", "success")
    return redirect(url_for("parent_dashboard"))


@app.route("/parent/notifications/read-all", methods=["POST"])
@login_required("parent")
def mark_notifications_read():
    user = current_user()
    Notification.query.filter_by(parent_id=user.user_id, is_read=False).update({"is_read": True})
    db.session.commit()
    flash("All notifications marked as read.", "info")
    return redirect(url_for("parent_dashboard"))


# ------------------ STAFF ROUTES ------------------


@app.route("/staff")
@login_required("staff")
def staff_dashboard():
    user = current_user()
    all_children = Child.query.order_by(Child.name.asc()).all()
    all_persons = PickupPerson.query.order_by(PickupPerson.name.asc()).all()
    requests = PickupRequest.query.order_by(PickupRequest.request_date.desc()).all()

    return render_template(
        "staff_dashboard.html",
        user=user,
        children=all_children,
        pickup_persons=all_persons,
        requests=requests,
    )


@app.route("/staff/requests/create", methods=["POST"])
@login_required("staff")
def staff_create_request():
    user = current_user()
    child_id = request.form.get("child_id", type=int)
    person_id = request.form.get("person_id", type=int)

    child = db.session.get(Child, child_id)
    person = db.session.get(PickupPerson, person_id)

    if not child or not person or child.parent_id != person.parent_id:
        flash("Select a child and an authorized pickup person belonging to that child's parent.", "error")
        return redirect(url_for("staff_dashboard"))

    req = PickupRequest(
        child_id=child.child_id,
        person_id=person.person_id,
        staff_id=user.user_id,
        initiated_by="staff",
        status="Waiting for Confirmation",
        gate_token=secrets.token_urlsafe(16),
    )
    db.session.add(req)
    db.session.flush()

    conf = Confirmation(
        request_id=req.request_id,
        parent_status="Pending",
        person_status="Pending",
    )
    db.session.add(conf)

    create_notification(
        parent_id=child.parent_id,
        request_id=req.request_id,
        message=f"{person.name} arrived at school to pick up {child.name}. Please review and confirm in your portal.",
        email_subject=f"GuardianGate: Pickup Verification Needed for {child.name}",
    )
    db.session.commit()
    flash(f"Verification request #{req.request_id} created for {child.name}.", "success")
    return redirect(url_for("staff_dashboard"))


@app.route("/staff/requests/<int:request_id>/action", methods=["POST"])
@login_required("staff")
def staff_request_action(request_id: int):
    user = current_user()
    action = request.form.get("action")  # 'reject' or 'complete'
    req = db.session.get(PickupRequest, request_id)

    if not req:
        flash("Pickup request not found.", "error")
        return redirect(url_for("staff_dashboard"))

    req.staff_id = user.user_id

    if action == "reject":
        req.status = "Rejected"
        if req.confirmation:
            req.confirmation.confirmation_date = datetime.utcnow()
        create_notification(
            parent_id=req.child.parent_id,
            request_id=req.request_id,
            message=f"Pickup request #{req.request_id} for {req.child.name} was REJECTED by school staff.",
            email_subject=f"GuardianGate: Pickup Rejected for {req.child.name}",
        )
        db.session.commit()
        flash(f"Request #{req.request_id} marked as Rejected.", "warning")

    elif action == "complete":
        if req.status != "Confirmed":
            flash("Cannot mark Completed unless both Parent and Pickup Person have Confirmed.", "error")
            return redirect(url_for("staff_dashboard"))
        req.status = "Completed"
        req.completed_at = datetime.utcnow()
        create_notification(
            parent_id=req.child.parent_id,
            request_id=req.request_id,
            message="Your child has been successfully picked up.",
            email_subject=f"GuardianGate: {req.child.name} Picked Up",
        )
        db.session.commit()
        flash(f"Request #{req.request_id} marked as Completed and parent notified.", "success")
    else:
        flash("Invalid action.", "error")

    return redirect(url_for("staff_dashboard"))


# ------------------ NO-LOGIN PICKUP PERSON GATE ROUTE ------------------


@app.route("/gate/<token>", methods=["GET", "POST"])
def gate_confirm(token: str):
    req = PickupRequest.query.filter_by(gate_token=token).first_or_404()

    if request.method == "POST":
        if req.status == "Completed":
            flash("This pickup is already marked as Completed.", "info")
            return redirect(url_for("gate_confirm", token=token))

        decision = request.form.get("decision")  # 'Confirmed' or 'Rejected'
        if decision not in {"Confirmed", "Rejected"}:
            flash("Invalid selection.", "error")
            return redirect(url_for("gate_confirm", token=token))

        conf = req.confirmation or Confirmation(request_id=req.request_id)
        conf.person_status = decision
        conf.confirmation_date = datetime.utcnow()
        db.session.add(conf)
        recompute_request_status(req)

        create_notification(
            parent_id=req.child.parent_id,
            request_id=req.request_id,
            message=f"Pickup person {req.pickup_person.name} selected '{decision}' at the gate for {req.child.name}.",
        )
        db.session.commit()
        flash(f"Your response ({decision}) has been recorded.", "success")
        return redirect(url_for("gate_confirm", token=token))

    return render_template("gate_confirm.html", req=req)


# ------------------ DEMO DATA SEEDER (FOR EASY TESTING) ------------------


@app.route("/seed-demo")
def seed_demo():
    if User.query.filter_by(email="parent@guardiangate.local").first():
        flash("Demo accounts already exist. You can log in with parent@guardiangate.local or staff@guardiangate.local (password: Demo@123).", "info")
        return redirect(url_for("login"))

    parent = User(name="Ananya Rao", phone="9845001122", email="parent@guardiangate.local", role="parent")
    parent.set_password("Demo@123")

    staff = User(name="Ramesh Kulkarni", phone="9845003344", email="staff@guardiangate.local", role="staff")
    staff.set_password("Demo@123")

    db.session.add_all([parent, staff])
    db.session.flush()

    child = Child(name="Aarav Rao", age=8, class_name="3rd Std - B", parent_id=parent.user_id)
    person = PickupPerson(
        name="Suresh Rao",
        phone="9845005566",
        relationship_to_child="Grandfather",
        photo_data=None,
        parent_id=parent.user_id,
    )
    db.session.add_all([child, person])
    db.session.flush()

    req = PickupRequest(
        child_id=child.child_id,
        person_id=person.person_id,
        staff_id=staff.user_id,
        initiated_by="staff",
        status="Waiting for Confirmation",
        gate_token="demo-gate-token-123",
    )
    db.session.add(req)
    db.session.flush()

    conf = Confirmation(
        request_id=req.request_id,
        parent_status="Pending",
        person_status="Pending",
    )
    db.session.add(conf)
    create_notification(
        parent_id=parent.user_id,
        request_id=req.request_id,
        message="Sample request: Suresh Rao arrived for Aarav Rao. Confirm in your dashboard or gate link.",
    )
    db.session.commit()

    flash("Demo data created! Login as Parent (parent@guardiangate.local) or Staff (staff@guardiangate.local) with password: Demo@123", "success")
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run(debug=True, port=5000)