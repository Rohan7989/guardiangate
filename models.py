from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()


class User(db.Model):
    __tablename__ = "users"

    user_id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(30), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # 'parent' or 'staff'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    children = db.relationship("Child", backref="parent", lazy=True, cascade="all, delete-orphan")
    pickup_persons = db.relationship(
        "PickupPerson", backref="parent", lazy=True, cascade="all, delete-orphan"
    )
    notifications = db.relationship(
        "Notification", backref="parent", lazy=True, cascade="all, delete-orphan"
    )

    def set_password(self, password: str):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class Child(db.Model):
    __tablename__ = "children"

    child_id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    age = db.Column(db.Integer, nullable=False)
    class_name = db.Column(db.String(60), nullable=False)
    parent_id = db.Column(db.Integer, db.ForeignKey("users.user_id"), nullable=False)

    requests = db.relationship("PickupRequest", backref="child", lazy=True, cascade="all, delete-orphan")


class PickupPerson(db.Model):
    __tablename__ = "pickup_persons"

    person_id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(30), nullable=False)
    relationship_to_child = db.Column(db.String(60), nullable=False, default="Guardian")
    photo_data = db.Column(db.Text, nullable=True)  # Base64 data URI (data:image/...)
    parent_id = db.Column(db.Integer, db.ForeignKey("users.user_id"), nullable=False)

    requests = db.relationship(
        "PickupRequest", backref="pickup_person", lazy=True, cascade="all, delete-orphan"
    )


class PickupRequest(db.Model):
    __tablename__ = "pickup_requests"

    request_id = db.Column(db.Integer, primary_key=True)
    child_id = db.Column(db.Integer, db.ForeignKey("children.child_id"), nullable=False)
    person_id = db.Column(
        db.Integer, db.ForeignKey("pickup_persons.person_id"), nullable=False
    )
    staff_id = db.Column(db.Integer, db.ForeignKey("users.user_id"), nullable=True)
    initiated_by = db.Column(db.String(20), nullable=False, default="parent")  # 'parent' or 'staff'
    request_date = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    # Statuses from synopsis:
    # 'Waiting for Confirmation', 'Confirmed', 'Rejected', 'Completed'
    status = db.Column(db.String(40), nullable=False, default="Waiting for Confirmation")
    gate_token = db.Column(db.String(64), unique=True, nullable=False)

    staff = db.relationship("User", foreign_keys=[staff_id], backref="handled_requests")
    confirmation = db.relationship(
        "Confirmation", backref="request", uselist=False, cascade="all, delete-orphan"
    )
    notifications = db.relationship(
        "Notification", backref="request", lazy=True, cascade="all, delete-orphan"
    )


class Confirmation(db.Model):
    __tablename__ = "confirmations"

    confirmation_id = db.Column(db.Integer, primary_key=True)
    request_id = db.Column(
        db.Integer, db.ForeignKey("pickup_requests.request_id"), unique=True, nullable=False
    )
    parent_status = db.Column(db.String(20), nullable=False, default="Pending")  # 'Pending', 'Confirmed', 'Rejected'
    person_status = db.Column(db.String(20), nullable=False, default="Pending")  # 'Pending', 'Confirmed', 'Rejected'
    confirmation_date = db.Column(db.DateTime, nullable=True)


class Notification(db.Model):
    __tablename__ = "notifications"

    notification_id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey("users.user_id"), nullable=False)
    request_id = db.Column(db.Integer, db.ForeignKey("pickup_requests.request_id"), nullable=True)
    message = db.Column(db.String(255), nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)