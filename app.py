import os
import csv
from datetime import datetime
from pathlib import Path
import secrets

from flask import current_app
from flask import Flask, render_template, request, redirect, url_for, flash, send_file, abort, jsonify
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

from config import Config
from models import db, User, Course, Enrollment, Event, EventEnrollment, Donation, Receipt, MediaAsset, Thread, Post

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # Ensure folders exist
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)
    Path("instance").mkdir(parents=True, exist_ok=True)
    Path("receipts").mkdir(parents=True, exist_ok=True)

    db.init_app(app)

    login = LoginManager()
    login.login_view = "login"
    login.init_app(app)

    @login.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    def is_admin():
        return current_user.is_authenticated and current_user.role == "admin"

    def is_instructor_or_admin():
        return current_user.is_authenticated and current_user.role in ("instructor", "admin")

    def money(amount_cents: int, currency: str = "USD") -> str:
        return f"{currency} {amount_cents/100:.2f}"

    def next_receipt_number(donation_id: int) -> str:
        # Simple deterministic receipt number; change format as you want.
        return f"R-{datetime.utcnow().strftime('%Y%m%d')}-{donation_id:08d}"

    def generate_receipt_pdf(app, receipt_number: str, donation: Donation) -> str:
        pdf_path = os.path.join("receipts", f"{receipt_number}.pdf")
        c = canvas.Canvas(pdf_path, pagesize=letter)
        width, height = letter

        y = height - 72
        c.setFont("Helvetica-Bold", 16)
        c.drawString(72, y, "Donation Receipt")
        y -= 30

        c.setFont("Helvetica", 11)
        c.drawString(72, y, f"Receipt Number: {receipt_number}")
        y -= 18
        c.drawString(72, y, f"Date: {donation.created_at.strftime('%B %d, %Y')}")
        y -= 18

        c.drawString(72, y, f"From: {app.config['RECEIPT_FROM_NAME']}")
        y -= 14
        c.drawString(72, y, f"Address: {app.config['RECEIPT_FROM_ADDRESS']}")
        y -= 14
        c.drawString(72, y, f"EIN: {app.config['RECEIPT_EIN']}")
        y -= 24

        c.setFont("Helvetica-Bold", 12)
        c.drawString(72, y, "Donor")
        y -= 16
        c.setFont("Helvetica", 11)
        c.drawString(72, y, f"Name: {donation.donor_name}")
        y -= 14
        c.drawString(72, y, f"Email: {donation.donor_email}")
        y -= 24

        c.setFont("Helvetica-Bold", 12)
        c.drawString(72, y, "Donation Details")
        y -= 16
        c.setFont("Helvetica", 11)
        c.drawString(72, y, f"Amount: {money(donation.amount_cents, donation.currency)}")
        y -= 14
        c.drawString(72, y, f"Processor: {donation.processor}")
        y -= 14
        if donation.campaign:
            c.drawString(72, y, f"Campaign: {donation.campaign}")
            y -= 14
        c.drawString(72, y, f"Restricted: {'Yes' if donation.restricted else 'No'}")
        y -= 24

        c.setFont("Helvetica", 10)
        c.drawString(72, y, "Tax Acknowledgement:")
        y -= 14
        c.drawString(72, y, "No goods or services were provided in exchange for this contribution.")
        y -= 24

        c.setFont("Helvetica-Oblique", 9)
        c.drawString(72, y, "Keep this receipt for your records.")
        c.showPage()
        c.save()
        return pdf_path

    @app.cli.command("init-db")
    def init_db():
        db.create_all()
        print("DB initialized.")

    # ---------- Pages ----------
    @app.get("/")
    def index():

        events = Event.query.order_by(Event.date.desc()).limit(6).all()  # includes past events
        courses = Course.query.order_by(Course.created_at.desc()).limit(6).all()
        threads = Thread.query.order_by(Thread.created_at.desc()).limit(5).all()
        return render_template("index.html", courses=courses, events=events, threads=threads)

    # ---------- Auth ----------
    @app.get("/register")
    def register():
        return render_template("auth_register.html")

    @app.post("/register")
    def register_post():
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or not password:
            flash("All fields are required.", "error")
            return redirect(url_for("register"))

        if User.query.filter_by(email=email).first():
            flash("Email already registered.", "error")
            return redirect(url_for("register"))

        u = User(name=name, email=email, role="user")
        u.set_password(password)
        db.session.add(u)
        db.session.commit()

        login_user(u)
        return redirect(url_for("index"))

    @app.get("/login")
    def login():
        return render_template("auth_login.html")

    @app.post("/login")
    def login_post():
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        u = User.query.filter_by(email=email).first()
        if not u or not u.check_password(password):
            flash("Invalid login.", "error")
            return redirect(url_for("login"))
        login_user(u)
        return redirect(url_for("index"))

    @app.get("/logout")
    @login_required
    def logout():
        logout_user()
        return redirect(url_for("index"))

    # =========================
    # USER: change password (logged-in)
    # =========================
    @app.get("/account/password")
    @login_required
    def account_password():
        return render_template("account_password.html", title="Change Password")

    @app.post("/account/password")
    @login_required
    def account_password_post():
        current_pw = request.form.get("current_password", "")
        new_pw = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")

        if not check_password_hash(current_user.password_hash, current_pw):
            flash("Current password is incorrect.", "error")
            return redirect(url_for("account_password"))

        if len(new_pw) < 8:
            flash("New password must be at least 8 characters.", "error")
            return redirect(url_for("account_password"))

        if new_pw != confirm:
            flash("Passwords do not match.", "error")
            return redirect(url_for("account_password"))

        current_user.password_hash = generate_password_hash(new_pw)
        db.session.commit()

        flash("Password updated.", "success")
        return redirect(url_for("account_password"))


    # =========================
    # ADMIN: users list, delete, reset password
    # =========================
    @app.get("/admin")
    @login_required
    def admin_home():
        admin_required()
        return redirect(url_for("admin_users"))

    @app.get("/admin/users")
    @login_required
    def admin_users():
        # Admin-only (recommended)
        if current_user.role != "admin":
            abort(403)

        users = User.query.order_by(User.id.asc()).all()
        return render_template("admin_users.html", title="Admin", users=users)

    @app.post("/admin/users/<int:user_id>/delete")
    @login_required
    def admin_delete_user(user_id):
        # Admin-only (recommended)
        if current_user.role != "admin":
            abort(403)

        if user_id == current_user.id:
            flash("You cannot delete your own account.", "error")
            return redirect(url_for("admin_users"))

        u = db.session.get(User, user_id)
        if not u:
            abort(404)

        db.session.delete(u)
        db.session.commit()
        flash("User deleted.", "success")
        return redirect(url_for("admin_users"))

    @app.post("/admin/users/<int:user_id>/reset-password")
    @login_required
    def admin_reset_password(user_id):
        # Admin-only (recommended)
        if current_user.role != "admin":
            abort(403)

        u = db.session.get(User, user_id)
        if not u:
            abort(404)

        # Generate a temporary password (admin can copy it)
        temp_pw = secrets.token_urlsafe(10)
        u.password_hash = generate_password_hash(temp_pw)
        db.session.commit()

        flash(f"Temporary password for {u.email}: {temp_pw}", "success")
        return redirect(url_for("admin_users"))


    # =========================
    # ADMIN: image upload
    # =========================
    @app.get("/admin/images")
    @login_required
    def admin_images():

        # Admin-only (recommended)
        if current_user.role != "admin":
            abort(403)

        upload_dir = os.path.join(current_app.static_folder, "uploads")
        os.makedirs(upload_dir, exist_ok=True)

        files = []
        for name in sorted(os.listdir(upload_dir)):
            if allowed_image(name):
                files.append(name)

        return render_template("admin_images.html", title="Image Upload", files=files)

    @app.post("/admin/images/upload")
    @login_required
    def admin_images_upload():
        # Admin-only (recommended)
        if current_user.role != "admin":
            abort(403)

        f = request.files.get("image")
        if not f or not f.filename:
            flash("No file selected.", "error")
            return redirect(url_for("admin_images"))

        if not allowed_image(f.filename):
            flash("Only image files are allowed (png/jpg/jpeg/webp/gif).", "error")
            return redirect(url_for("admin_images"))

        upload_dir = os.path.join(current_app.static_folder, "uploads")
        os.makedirs(upload_dir, exist_ok=True)

        filename = secure_filename(f.filename)
        # avoid overwriting: add random prefix
        filename = f"{secrets.token_hex(4)}_{filename}"

        f.save(os.path.join(upload_dir, filename))
        flash("Image uploaded.", "success")
        return redirect(url_for("admin_images"))


    # ---------- Events ----------

    @app.get("/events")
    def events():
        items = Event.query.order_by(Event.created_at.desc()).all()
        return render_template("events.html", event=items)

    @app.get("/events/<int:event_id>")
    def event_detail(event_id):
        e = db.session.get(Event, event_id)
        if not e:
            abort(404)

        enrolled = False

        # Count registered users
        count = EventEnrollment.query.filter_by(
            event_id=event_id,
            status="registered"
        ).count()

        # Check if current user is enrolled
        if current_user.is_authenticated:
            enrolled = EventEnrollment.query.filter_by(
                user_id=current_user.id,
                event_id=event_id,
                status="registered"
            ).first() is not None

        # Admin: fetch list of registered users
        registered_users = []
        if current_user.is_authenticated and current_user.role == "admin":
            registered_users = (
                db.session.query(User)
                .join(EventEnrollment, User.id == EventEnrollment.user_id)
                .filter(
                    EventEnrollment.event_id == event_id,
                    EventEnrollment.status == "registered"
                )
                .all()
            )

        return render_template(
            "event_detail.html",
            event=e,
            enrolled=enrolled,
            enrolled_count=count,
            registered_users=registered_users
        )
    @app.get("/events/create")
    @login_required
    def event_create():
        if not is_instructor_or_admin():
            abort(403)

        # empty container for template (create mode)
        event = Event(
            name="",
            presenter="",
            about="",
            location="",
            requirements="",
            capacity=0,
            created_by=current_user.id,
            date=datetime.utcnow(),  # default value for datetime-local
        )
        return render_template("event_create.html", event=event, mode="create")

    @app.post("/events/create")
    @login_required
    def event_create_post():
        if not is_instructor_or_admin():
            abort(403)

        name = request.form.get("name", "").strip()
        date_str = request.form.get("date", "").strip()  # from <input type="datetime-local">
        presenter = request.form.get("presenter", "").strip()
        about = request.form.get("about", "").strip()
        location = request.form.get("location", "").strip()
        requirements = request.form.get("requirements", "").strip() or None

        capacity_raw = request.form.get("capacity", "0").strip()
        try:
            capacity = int(capacity_raw or 0)
            if capacity < 0:
                capacity = 0
        except ValueError:
            capacity = 0

        # Validate required fields
        if not (name and date_str and presenter and about and location):
            flash("Missing required fields (name, date, presenter, about, location).", "error")
            return redirect(url_for("course_create"))

        # Parse datetime-local: "YYYY-MM-DDTHH:MM"
        try:
            date = datetime.strptime(date_str, "%Y-%m-%dT%H:%M")
        except ValueError:
            flash("Invalid date format.", "error")
            return redirect(url_for("course_create"))

        c = Event(
            name=name,
            date=date,
            presenter=presenter,
            about=about,
            location=location,
            requirements=requirements,
            capacity=capacity,
            created_by=current_user.id,
        )

        db.session.add(c)
        db.session.commit()

        print(f"[DEBUG] Created event id={c.id} name={c.name}")  # debug print

        return redirect(url_for("event_detail", event_id=c.id))

    @app.post("/events/<int:event_id>/enroll")
    @login_required
    def event_enroll(event_id):
        c = db.session.get(Event, event_id)
        if not c:
            abort(404)
        # capacity check
        if c.capacity and EventEnrollment.query.filter_by(event_id=event_id, status="registered").count() >= c.capacity:
            flash("Event is full.", "error")
            return redirect(url_for("event_detail", event_id))

        existing = EventEnrollment.query.filter_by(user_id=current_user.id, event_id=event_id).first()
        if existing:
            existing.status = "registered"
        else:
            db.session.add(EventEnrollment(user_id=current_user.id, event_id=event_id, status="registered"))
        db.session.commit()
        flash("Registered.", "ok")
        return redirect(url_for("event_detail", event_id=event_id))

    @app.post("/events/<int:event_id>/cancel")
    @login_required
    def event_cancel(event_id):
        e = Enrollment.query.filter_by(user_id=current_user.id, event_id=event_id).first()
        if e:
            e.status = "cancelled"
            db.session.commit()
            flash("Registration cancelled.", "ok")
        return redirect(url_for("event_detail", event_id=event_id))

    @app.get("/events/delete")
    @login_required
    def events_delete_page():
        # Admin-only (recommended)
        if current_user.role != "admin":
            abort(403)

        items = Event.query.order_by(Event.date.desc()).all()
        return render_template("delete_event.html", events=items)

    @app.post("/events/<int:event_id>/delete")
    @login_required
    def event_delete_post(event_id):
        if current_user.role != "admin":
            abort(403)

        e = db.session.get(Event, event_id)
        if not e:
            abort(404)

        # Optional: delete related registrations first (avoids FK issues if you later add constraints)
        EventEnrollment.query.filter_by(event_id=event_id).delete()

        db.session.delete(e)
        db.session.commit()

        flash(f"Deleted event #{event_id}: {e.name}", "ok")
        return redirect(url_for("events_delete_page"))   
    # ---------- Events ----------
    # ---------- Courses ----------
    @app.get("/courses")
    def courses():
        items = Course.query.order_by(Course.created_at.desc()).all()
        return render_template("courses.html", courses=items)

    @app.get("/courses/<int:course_id>")
    def course_detail(course_id):
        c = db.session.get(Course, course_id)
        if not c:
            abort(404)

        enrolled = False
        count = Enrollment.query.filter_by(course_id=course_id, status="registered").count()

        if current_user.is_authenticated:
            enrolled = Enrollment.query.filter_by(
                user_id=current_user.id,
                course_id=course_id,
                status="registered"
            ).first() is not None

        registered_users = []
        if current_user.is_authenticated and current_user.role == "admin":
            registered_users = (
                db.session.query(User)
                .join(Enrollment, User.id == Enrollment.user_id)
                .filter(
                    Enrollment.course_id == course_id,
                    Enrollment.status == "registered"
                )
                .all()
            )

        return render_template(
            "course_detail.html",
            course=c,
            enrolled=enrolled,
            enrolled_count=count,
            registered_users=registered_users
        )
    @app.get("/courses/create")
    @login_required
    def course_create():
        if not is_instructor_or_admin():
            abort(403)

        # empty container for template (create mode)
        course = Course(
            name="",
            presenter="",
            about="",
            location="",
            requirements="",
            capacity=0,
            created_by=current_user.id,
            date=datetime.utcnow(),  # default value for datetime-local
        )
        return render_template("course_create.html", course=course, mode="create")

    @app.post("/courses/create")
    @login_required
    def course_create_post():
        if not is_instructor_or_admin():
            abort(403)

        name = request.form.get("name", "").strip()
        date_str = request.form.get("date", "").strip()  # from <input type="datetime-local">
        presenter = request.form.get("presenter", "").strip()
        about = request.form.get("about", "").strip()
        location = request.form.get("location", "").strip()
        requirements = request.form.get("requirements", "").strip() or None

        capacity_raw = request.form.get("capacity", "0").strip()
        try:
            capacity = int(capacity_raw or 0)
            if capacity < 0:
                capacity = 0
        except ValueError:
            capacity = 0

        # Validate required fields
        if not (name and date_str and presenter and about and location):
            flash("Missing required fields (name, date, presenter, about, location).", "error")
            return redirect(url_for("course_create"))

        # Parse datetime-local: "YYYY-MM-DDTHH:MM"
        try:
            date = datetime.strptime(date_str, "%Y-%m-%dT%H:%M")
        except ValueError:
            flash("Invalid date format.", "error")
            return redirect(url_for("course_create"))

        c = Course(
            name=name,
            date=date,
            presenter=presenter,
            about=about,
            location=location,
            requirements=requirements,
            capacity=capacity,
            created_by=current_user.id,
        )

        db.session.add(c)
        db.session.commit()

        print(f"[DEBUG] Created course id={c.id} name={c.name}")  # debug print

        return redirect(url_for("course_detail", course_id=c.id))

    @app.post("/courses/<int:course_id>/enroll")
    @login_required
    def course_enroll(course_id):
        c = db.session.get(Course, course_id)
        if not c:
            abort(404)
        # capacity check
        if c.capacity and Enrollment.query.filter_by(course_id=course_id, status="registered").count() >= c.capacity:
            flash("Course is full.", "error")
            return redirect(url_for("course_detail", course_id=course_id))

        existing = Enrollment.query.filter_by(user_id=current_user.id, course_id=course_id).first()
        if existing:
            existing.status = "registered"
        else:
            db.session.add(Enrollment(user_id=current_user.id, course_id=course_id, status="registered"))
        db.session.commit()
        flash("Registered.", "ok")
        return redirect(url_for("course_detail", course_id=course_id))

    @app.post("/courses/<int:course_id>/cancel")
    @login_required
    def course_cancel(course_id):
        e = Enrollment.query.filter_by(user_id=current_user.id, course_id=course_id).first()
        if e:
            e.status = "cancelled"
            db.session.commit()
            flash("Registration cancelled.", "ok")
        return redirect(url_for("course_detail", course_id=course_id))

    @app.get("/courses/delete")
    @login_required
    def courses_delete_page():
        if current_user.role != "admin":
            abort(403)

        items = Course.query.order_by(Course.date.desc()).all()
        return render_template("course_delete.html", courses=items)


    @app.post("/courses/<int:course_id>/delete")
    @login_required
    def course_delete_post(course_id):
        if current_user.role != "admin":
            abort(403)

        c = db.session.get(Course, course_id)
        if not c:
            abort(404)

        # delete related course enrollments first (avoids FK issues)
        Enrollment.query.filter_by(course_id=course_id).delete()

        db.session.delete(c)
        db.session.commit()

        flash(f"Deleted course #{course_id}: {c.name}", "ok")
        return redirect(url_for("courses_delete_page")) 

    # ---------- Donations ----------
    @app.get("/donate")
    def donate():
        return render_template("donate.html")

    @app.post("/donate")
    def donate_post():
        # MVP: record donation as "manual". You can later replace with Stripe Checkout and confirm webhook.
        donor_name = request.form.get("donor_name", "").strip()
        donor_email = request.form.get("donor_email", "").strip().lower()
        amount = request.form.get("amount", "").strip()
        campaign = request.form.get("campaign", "").strip() or None
        restricted = True if request.form.get("restricted") == "on" else False

        if not donor_name or not donor_email or not amount:
            flash("Name, email, amount required.", "error")
            return redirect(url_for("donate"))

        try:
            amount_cents = int(round(float(amount) * 100))
            if amount_cents <= 0:
                raise ValueError()
        except Exception:
            flash("Invalid amount.", "error")
            return redirect(url_for("donate"))

        d = Donation(
            donor_user_id=current_user.id if current_user.is_authenticated else None,
            donor_name=donor_name,
            donor_email=donor_email,
            amount_cents=amount_cents,
            currency="USD",
            processor="manual",
            campaign=campaign,
            restricted=restricted,
        )
        db.session.add(d)
        db.session.commit()

        # Create receipt immediately
        receipt_number = next_receipt_number(d.id)
        pdf_path = generate_receipt_pdf(app, receipt_number, d)
        r = Receipt(donation_id=d.id, receipt_number=receipt_number, pdf_path=pdf_path)
        db.session.add(r)
        db.session.commit()

        return redirect(url_for("donation_thanks", donation_id=d.id))

    @app.get("/donation/thanks/<int:donation_id>")
    def donation_thanks(donation_id):
        d = db.session.get(Donation, donation_id)
        if not d:
            abort(404)
        r = Receipt.query.filter_by(donation_id=donation_id).first()
        return render_template("donation_thanks.html", donation=d, receipt=r)

    @app.get("/receipts")
    @login_required
    def receipts():
        # Show receipts tied to user email or user id
        qs = Donation.query.filter(
            (Donation.donor_user_id == current_user.id) | (Donation.donor_email == current_user.email)
        ).order_by(Donation.created_at.desc()).all()
        receipts_map = {rc.donation_id: rc for rc in Receipt.query.all()}
        return render_template("receipts.html", donations=qs, receipts_map=receipts_map, money=money)

    @app.get("/receipts/<receipt_number>.pdf")
    @login_required
    def receipt_pdf(receipt_number):
        r = Receipt.query.filter_by(receipt_number=receipt_number).first()
        if not r:
            abort(404)
        d = db.session.get(Donation, r.donation_id)
        if not d:
            abort(404)
        # Access control: user must match donor email or donor user
        if not (d.donor_user_id == current_user.id or d.donor_email == current_user.email or is_admin()):
            abort(403)
        return send_file(r.pdf_path, as_attachment=True, download_name=f"{receipt_number}.pdf")

    # ---------- Accounting (simple ledger export) ----------
    @app.get("/admin/accounting")
    @login_required
    def admin_accounting():
        if not is_admin():
            abort(403)
        donations = Donation.query.order_by(Donation.created_at.desc()).limit(200).all()
        return render_template("admin_accounting.html", donations=donations, money=money)

    @app.get("/admin/accounting/export.csv")
    @login_required
    def admin_export_csv():
        if not is_admin():
            abort(403)
        path = os.path.join("instance", "donations_export.csv")
        donations = Donation.query.order_by(Donation.created_at.desc()).all()
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["id","created_at","donor_name","donor_email","amount_cents","currency","processor","processor_ref","campaign","restricted"])
            for d in donations:
                w.writerow([d.id, d.created_at.isoformat(), d.donor_name, d.donor_email, d.amount_cents, d.currency, d.processor, d.processor_ref, d.campaign, d.restricted])
        return send_file(path, as_attachment=True, download_name="donations_export.csv")

    # ---------- Media ----------
    @app.get("/media")
    @login_required
    def media():
        assets = MediaAsset.query.order_by(MediaAsset.created_at.desc()).all()
        return render_template("media.html", assets=assets)

    @app.post("/media/upload")
    @login_required
    def media_upload():
        f = request.files.get("file")
        if not f:
            flash("No file.", "error")
            return redirect(url_for("media"))

        original = f.filename or "file"
        safe = secure_filename(original)
        if not safe:
            flash("Invalid filename.", "error")
            return redirect(url_for("media"))

        save_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{int(datetime.utcnow().timestamp())}_{safe}")
        f.save(save_path)

        a = MediaAsset(
            filename=os.path.basename(save_path),
            original_name=original,
            mimetype=f.mimetype or "application/octet-stream",
            uploaded_by=current_user.id,
        )
        db.session.add(a)
        db.session.commit()
        flash("Uploaded.", "ok")
        return redirect(url_for("media"))

    @app.get("/uploads/<path:filename>")
    def uploaded_file(filename):
        # Public read for MVP; tighten later (role-based if needed).
        path = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        if not os.path.exists(path):
            abort(404)
        return send_file(path)

    # ---------- Forum ----------
    @app.get("/forum")
    def forum():
        threads = Thread.query.order_by(Thread.created_at.desc()).all()
        return render_template("forum.html", threads=threads)

    @app.get("/forum/create")
    @login_required
    def thread_create():
        return render_template("thread_create.html")

    @app.post("/forum/create")
    @login_required
    def thread_create_post():
        title = request.form.get("title", "").strip()
        body = request.form.get("body", "").strip()
        if not title or not body:
            flash("Title and body required.", "error")
            return redirect(url_for("thread_create"))
        t = Thread(title=title, created_by=current_user.id)
        db.session.add(t)
        db.session.commit()
        p = Post(thread_id=t.id, created_by=current_user.id, body=body)
        db.session.add(p)
        db.session.commit()
        return redirect(url_for("thread", thread_id=t.id))

    @app.get("/forum/<int:thread_id>")
    def thread(thread_id):
        t = db.session.get(Thread, thread_id)
        if not t:
            abort(404)
        posts = Post.query.filter_by(thread_id=thread_id).order_by(Post.created_at.asc()).all()
        return render_template("thread.html", thread=t, posts=posts)

    @app.post("/forum/<int:thread_id>/reply")
    @login_required
    def reply(thread_id):
        t = db.session.get(Thread, thread_id)
        if not t:
            abort(404)
        body = request.form.get("body", "").strip()
        if not body:
            flash("Reply cannot be empty.", "error")
            return redirect(url_for("thread", thread_id=thread_id))
        db.session.add(Post(thread_id=thread_id, created_by=current_user.id, body=body))
        db.session.commit()
        return redirect(url_for("thread", thread_id=thread_id))

    # ---------- Simple API (for JS) ----------
    @app.get("/api/courses")
    def api_courses():
        items = Course.query.order_by(Course.created_at.desc()).all()
        return jsonify([{"id": c.id, "title": c.title, "capacity": c.capacity} for c in items])

    @app.get("/about")
    def about():
        return render_template("about.html", title="About Us")

    return app

app = create_app()

if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        # OPTIONAL: create default admin if none exists
        if not User.query.filter_by(email="admin@example.com").first():
            admin = User(name="Admin", email="admin@example.com", role="admin")
            admin.set_password("admin1234")  # change immediately
            db.session.add(admin)
            db.session.commit()
            print("Created default admin: admin@example.com / admin1234")
    app.run(debug=True)