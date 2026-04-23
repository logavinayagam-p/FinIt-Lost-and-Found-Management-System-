from flask import Flask, render_template, request, redirect, session, jsonify
from datetime import datetime
import uuid, os, base64, smtplib, anthropic
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.secret_key = "change-this-in-production"

# ── Upload config ─────────────────────────────────────────────────────────────
UPLOAD_FOLDER   = os.path.join(os.path.dirname(__file__), 'static', 'uploads')
ALLOWED_EXT     = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024   # 8 MB limit

# ── Email config ──────────────────────────────────────────────────────────────
SMTP_HOST     = "smtp.gmail.com"
SMTP_PORT     = 587
SMTP_USER     = "your_findit_email@gmail.com"     # ← replace with your Gmail
SMTP_PASSWORD = "your_gmail_app_password"          # ← replace with Gmail App Password
EMAIL_ENABLED = True                               # set False during testing

# ── Anthropic client (for AI image comparison) ────────────────────────────────
#    Set ANTHROPIC_API_KEY in your environment:  export ANTHROPIC_API_KEY="sk-ant-..."
ai_client = anthropic.Anthropic()   # reads ANTHROPIC_API_KEY automatically

# ── In-memory stores ──────────────────────────────────────────────────────────
users = {
    'admin': {
        'password': 'admin123',
        'role':     'admin',
        'name':     'Administrator',
        'email':    'admin@findit.com',
    }
}
lost_items  = []
found_items = []


# ── Helpers ───────────────────────────────────────────────────────────────────
def current_user():
    return session.get('user')

def get_user():
    return users.get(current_user(), {})

def is_admin():
    return get_user().get('role') == 'admin'

def login_required(fn):
    from functools import wraps
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user():
            return redirect('/')
        return fn(*args, **kwargs)
    return wrapper

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXT

def save_image(file_field_name):
    """Save an uploaded image, return its URL path or None."""
    f = request.files.get(file_field_name)
    if f and f.filename and allowed_file(f.filename):
        ext      = f.filename.rsplit('.', 1)[1].lower()
        fname    = f"{uuid.uuid4().hex}.{ext}"
        f.save(os.path.join(app.config['UPLOAD_FOLDER'], fname))
        return f"/static/uploads/{fname}"
    return None

def image_path_to_b64(url_path):
    """Convert /static/uploads/xyz.jpg → base64 string for Anthropic API."""
    if not url_path:
        return None, None
    disk_path = os.path.join(os.path.dirname(__file__), url_path.lstrip('/'))
    if not os.path.exists(disk_path):
        return None, None
    ext = disk_path.rsplit('.', 1)[-1].lower()
    mime = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
            'png': 'image/png', 'gif': 'image/gif', 'webp': 'image/webp'}.get(ext, 'image/jpeg')
    with open(disk_path, 'rb') as fh:
        return base64.standard_b64encode(fh.read()).decode(), mime


# ── AI Image Comparison ───────────────────────────────────────────────────────
def ai_compare_images(lost_item, found_item):
    """
    Use Claude Vision to compare the lost and found item images.
    Returns a dict: { match: bool, confidence: str, reason: str }
    """
    lost_b64,  lost_mime  = image_path_to_b64(lost_item.get('image_url'))
    found_b64, found_mime = image_path_to_b64(found_item.get('image_url'))

    # If either item has no image we skip visual comparison
    if not lost_b64 or not found_b64:
        return None

    prompt = (
        "You are an expert at comparing photos of lost and found items. "
        "I will give you two images. The first is a photo of a LOST item, "
        "the second is a photo of a FOUND item. "
        "Decide if they are likely the SAME physical object. "
        "Respond ONLY with valid JSON, no markdown, exactly:\n"
        '{"match": true/false, "confidence": "high|medium|low", '
        '"reason": "one sentence explanation"}'
    )

    try:
        response = ai_client.messages.create(
            model="claude-opus-4-5",
            max_tokens=256,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text",  "text": "Lost item photo:"},
                    {"type": "image", "source": {"type": "base64", "media_type": lost_mime,  "data": lost_b64}},
                    {"type": "text",  "text": "Found item photo:"},
                    {"type": "image", "source": {"type": "base64", "media_type": found_mime, "data": found_b64}},
                    {"type": "text",  "text": prompt},
                ]
            }]
        )
        import json
        text = response.content[0].text.strip()
        return json.loads(text)
    except Exception as e:
        print(f"[AI COMPARE ERROR] {e}")
        return None


# ── Core email sender ─────────────────────────────────────────────────────────
def send_email(to_email, subject, html_body):
    if not EMAIL_ENABLED:
        print(f"[EMAIL DISABLED] Would send to {to_email}: {subject}")
        return
    try:
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        msg['From']    = f"FindIt <{SMTP_USER}>"
        msg['To']      = to_email
        msg.attach(MIMEText(html_body, 'html'))
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
            s.starttls()
            s.login(SMTP_USER, SMTP_PASSWORD)
            s.sendmail(SMTP_USER, to_email, msg.as_string())
        print(f"[EMAIL SENT] {subject} → {to_email}")
    except Exception as e:
        print(f"[EMAIL ERROR] {e}")


def email_template(header_color, icon, title, body_html):
    return f"""
    <!DOCTYPE html>
    <html>
    <body style="margin:0;padding:20px;background:#0a0a1a;font-family:Arial,sans-serif;">
    <div style="max-width:580px;margin:auto;background:#0f0c29;border-radius:18px;overflow:hidden;
                border:1px solid rgba(255,255,255,.1);box-shadow:0 20px 60px rgba(0,0,0,.5);">
      <div style="background:{header_color};padding:2rem;text-align:center;">
        <div style="font-size:3rem;margin-bottom:.5rem;">{icon}</div>
        <h1 style="margin:0;font-size:1.6rem;color:white;letter-spacing:-0.5px;">{title}</h1>
        <p style="margin:.4rem 0 0;color:rgba(255,255,255,.7);font-size:.85rem;">FindIt — Reuniting people with their belongings</p>
      </div>
      <div style="padding:2rem;">{body_html}</div>
      <div style="background:rgba(255,255,255,.04);padding:1rem 2rem;text-align:center;border-top:1px solid rgba(255,255,255,.07);">
        <p style="margin:0;font-size:.75rem;color:rgba(255,255,255,.3);">
          This email was sent by <strong style="color:#a78bfa;">FindIt</strong> because a match was found for your item.<br>
          Please do not reply to this email.
        </p>
      </div>
    </div>
    </body></html>
    """


def notify_match(lost_item, found_item, ai_result=None):
    """Send match emails to both the person who lost and who found the item."""
    item_name  = lost_item['item_name'].title()

    lost_user  = users.get(lost_item.get('reported_by', ''), {})
    found_user = users.get(found_item.get('reported_by', ''), {})

    lost_email  = lost_user.get('email')  or lost_item.get('reporter_email', '')
    found_email = found_user.get('email') or found_item.get('reporter_email', '')
    lost_name   = lost_user.get('name')   or lost_item.get('person_name', 'there')
    found_name  = found_user.get('name')  or found_item.get('person_name', 'there')

    # Build AI result snippet (shown in both emails if available)
    ai_html = ""
    if ai_result:
        conf_color = {"high": "#6ee7b7", "medium": "#fcd34d", "low": "#f9a8d4"}.get(
            ai_result.get("confidence", "low"), "#f9a8d4")
        ai_html = f"""
        <div style="background:rgba(124,58,237,.12);border:1px solid rgba(124,58,237,.3);
                    border-radius:10px;padding:1rem 1.25rem;margin:1rem 0;font-size:.85rem;">
          <p style="margin:0 0 .35rem;font-size:.7rem;text-transform:uppercase;letter-spacing:.5px;color:rgba(255,255,255,.4);">
            🤖 AI Visual Comparison
          </p>
          <p style="margin:0;color:rgba(255,255,255,.8);">
            Visual match: <strong style="color:{conf_color};">
              {'✅ Likely same item' if ai_result.get('match') else '⚠️ May differ visually'}
            </strong>
            &nbsp;·&nbsp; Confidence: <strong style="color:{conf_color};">{ai_result.get('confidence','—').title()}</strong>
          </p>
          <p style="margin:.4rem 0 0;color:rgba(255,255,255,.5);font-size:.8rem;">{ai_result.get('reason','')}</p>
        </div>
        """

    # ── Email to the person who LOST the item ─────────────────────────────────
    if lost_email:
        body = f"""
        <p style="color:rgba(255,255,255,.85);font-size:1rem;line-height:1.7;">
          Hi <strong style="color:#a78bfa;">{lost_name}</strong>,
        </p>
        <p style="color:rgba(255,255,255,.7);line-height:1.8;">
          We have great news! 🎉 Someone has reported finding your
          <strong style="color:white;">{item_name}</strong>.
          Here are the finder's contact details:
        </p>
        {ai_html}
        <div style="background:rgba(16,185,129,.1);border:1px solid rgba(16,185,129,.25);border-radius:12px;padding:1.25rem 1.5rem;margin:1.25rem 0;">
          <p style="margin:0 0 .3rem;font-size:.75rem;text-transform:uppercase;letter-spacing:.5px;color:rgba(255,255,255,.4);">Finder Details</p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">👤 Name</span> <strong>{found_item.get('person_name','—')}</strong></p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">📞 Phone</span> <strong style="color:#6ee7b7;">{found_item.get('phone','—')}</strong></p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">📍 Found at</span> {found_item.get('location','—')}</p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">📅 Date</span> {found_item.get('date','—')}</p>
        </div>
        <p style="color:rgba(255,255,255,.55);font-size:.88rem;line-height:1.7;">
          Please contact the finder directly to verify and collect your item.
          Remember to carry an ID for verification.
        </p>
        <div style="text-align:center;margin-top:1.5rem;">
          <a href="http://localhost:5000/match"
             style="display:inline-block;padding:.75rem 2rem;background:linear-gradient(135deg,#7c3aed,#06b6d4);
                    color:white;border-radius:999px;text-decoration:none;font-weight:600;font-size:.9rem;">
            View Match on FindIt →
          </a>
        </div>
        """
        send_email(lost_email,
                   f"🎉 Match Found — Your lost {item_name} has been found!",
                   email_template("linear-gradient(135deg,#7c3aed,#ec4899)",
                                  "🔍", f"Match Found for Your Lost {item_name}!", body))

    # ── Email to the person who FOUND the item ────────────────────────────────
    if found_email:
        body = f"""
        <p style="color:rgba(255,255,255,.85);font-size:1rem;line-height:1.7;">
          Hi <strong style="color:#6ee7b7;">{found_name}</strong>,
        </p>
        <p style="color:rgba(255,255,255,.7);line-height:1.8;">
          Thank you for reporting the found <strong style="color:white;">{item_name}</strong>! 🙌
          We found a match — someone has reported losing this item.
          Here are their contact details:
        </p>
        {ai_html}
        <div style="background:rgba(124,58,237,.1);border:1px solid rgba(124,58,237,.3);border-radius:12px;padding:1.25rem 1.5rem;margin:1.25rem 0;">
          <p style="margin:0 0 .3rem;font-size:.75rem;text-transform:uppercase;letter-spacing:.5px;color:rgba(255,255,255,.4);">Owner Details</p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">👤 Name</span> <strong>{lost_item.get('person_name','—')}</strong></p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">📞 Phone</span> <strong style="color:#a78bfa;">{lost_item.get('phone','—')}</strong></p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">📍 Lost at</span> {lost_item.get('location','—')}</p>
          <p style="margin:.4rem 0;color:rgba(255,255,255,.85);"><span style="color:rgba(255,255,255,.45);min-width:80px;display:inline-block;">📅 Date</span> {lost_item.get('date','—')}</p>
        </div>
        <p style="color:rgba(255,255,255,.55);font-size:.88rem;line-height:1.7;">
          The owner may reach out to you soon. You're making someone's day —
          thank you for being a part of the FindIt community! 💜
        </p>
        <div style="text-align:center;margin-top:1.5rem;">
          <a href="http://localhost:5000/match"
             style="display:inline-block;padding:.75rem 2rem;background:linear-gradient(135deg,#10b981,#06b6d4);
                    color:white;border-radius:999px;text-decoration:none;font-weight:600;font-size:.9rem;">
            View Match on FindIt →
          </a>
        </div>
        """
        send_email(found_email,
                   f"✅ Owner Found — {item_name} matched with its owner!",
                   email_template("linear-gradient(135deg,#10b981,#06b6d4)",
                                  "🎉", f"Owner Found for the {item_name} You Reported!", body))


def check_and_notify_matches(new_item, kind):
    """After adding an item, check for name matches and run AI comparison + email."""
    if kind == 'lost':
        for found in found_items:
            if found['item_name'].lower() == new_item['item_name'].lower():
                ai_result = ai_compare_images(new_item, found)
                notify_match(new_item, found, ai_result)
    else:
        for lost in lost_items:
            if lost['item_name'].lower() == new_item['item_name'].lower():
                ai_result = ai_compare_images(lost, new_item)
                notify_match(lost, new_item, ai_result)


# ── AUTH ROUTES ───────────────────────────────────────────────────────────────
@app.route('/')
def home():
    return render_template('login.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username  = request.form.get('username', '').strip()
        full_name = request.form.get('full_name', '').strip()
        email     = request.form.get('email', '').strip()
        password  = request.form.get('password', '')
        confirm   = request.form.get('confirm', '')

        # ── Validation (checked BEFORE touching users dict) ────────────────────
        if not username:
            return render_template('register.html', error="Username cannot be empty.")
        if not full_name:
            return render_template('register.html', error="Full name is required.")
        if not email or '@' not in email:
            return render_template('register.html', error="Please enter a valid email.")
        if len(password) < 6:
            return render_template('register.html', error="Password must be at least 6 characters.")
        if password != confirm:
            return render_template('register.html', error="Passwords do not match.")

        # ── FIX: check username collision BEFORE saving ────────────────────────
        if username in users:
            return render_template('register.html',
                                   error="That username is already taken. Please choose another.")

        # ── Also check for duplicate email ────────────────────────────────────
        if any(u.get('email', '').lower() == email.lower() for u in users.values()):
            return render_template('register.html',
                                   error="An account with that email already exists.")

        # ── Create user ────────────────────────────────────────────────────────
        users[username] = {
            'password': password,
            'role':     'user',
            'name':     full_name,
            'email':    email,
        }

        # Welcome email — failure must NOT prevent redirect
        try:
            welcome_body = f"""
            <p style="color:rgba(255,255,255,.85);font-size:1rem;">Hi <strong style="color:#a78bfa;">{full_name}</strong>,</p>
            <p style="color:rgba(255,255,255,.7);line-height:1.8;">
              Your FindIt account has been created successfully! You can now report lost or found items,
              and we'll automatically email you if a match is found.
            </p>
            <div style="background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.1);border-radius:12px;
                        padding:1rem 1.25rem;margin:1.25rem 0;font-size:.88rem;color:rgba(255,255,255,.6);">
              <strong style="color:white;">Your account:</strong><br>
              Username: <strong style="color:#a78bfa;">{username}</strong><br>
              Email: {email}
            </div>
            <div style="text-align:center;margin-top:1.5rem;">
              <a href="http://localhost:5000/"
                 style="display:inline-block;padding:.75rem 2rem;background:linear-gradient(135deg,#7c3aed,#06b6d4);
                        color:white;border-radius:999px;text-decoration:none;font-weight:600;">
                Go to FindIt →
              </a>
            </div>
            """
            welcome_html = email_template(
                "linear-gradient(135deg,#7c3aed,#06b6d4)",
                "👋", "Welcome to FindIt!", welcome_body
            )
            send_email(email, "Welcome to FindIt! 🎉", welcome_html)
        except Exception as e:
            print(f"[WELCOME EMAIL ERROR] {e}")

        # ── Auto-login & redirect ──────────────────────────────────────────────
        session['user'] = username
        return redirect('/dashboard')

    return render_template('register.html')


@app.route('/login', methods=['POST'])
def login():
    username = request.form.get('username', '').strip()
    password = request.form.get('password', '')
    u = users.get(username)
    if u and u['password'] == password:
        session['user'] = username
        return redirect('/dashboard')
    return render_template('login.html', error="Invalid username or password.")


@app.route('/logout')
def logout():
    session.clear()
    return redirect('/')


# ── DASHBOARD ─────────────────────────────────────────────────────────────────
@app.route('/dashboard')
@login_required
def dashboard():
    q    = request.args.get('q', '').strip().lower()
    filt = request.args.get('filter', 'all')
    popup = request.args.get('popup', '')

    def matches_query(item):
        return (not q or
                q in item['item_name'].lower() or
                q in item.get('person_name', '').lower() or
                q in item.get('location', '').lower() or
                q in item.get('description', '').lower())

    lost  = [i for i in lost_items  if matches_query(i)]
    found = [i for i in found_items if matches_query(i)]

    if filt == 'claimed':
        lost  = [i for i in lost  if i.get('status') == 'claimed']
        found = [i for i in found if i.get('status') == 'claimed']
    elif filt == 'open':
        lost  = [i for i in lost  if i.get('status', 'open') == 'open']
        found = [i for i in found if i.get('status', 'open') == 'open']

    u = get_user()
    return render_template('dashboard.html',
                           lost=lost, found=found,
                           q=q, filt=filt, popup=popup,
                           user=current_user(),
                           user_name=u.get('name', current_user()),
                           is_admin=is_admin())


# ── ADD ITEMS ─────────────────────────────────────────────────────────────────
def make_item(form, image_url=None):
    return {
        'id':             str(uuid.uuid4())[:8],
        'item_name':      form.get('item_name', '').strip(),
        'person_name':    form.get('person_name', '').strip(),
        'phone':          form.get('phone', '').strip(),
        'location':       form.get('location', '').strip(),
        'description':    form.get('description', '').strip(),
        'date':           form.get('date', '').strip(),
        'status':         'open',
        'reported_by':    current_user(),
        'reporter_email': get_user().get('email', ''),
        'created_at':     datetime.now().strftime('%Y-%m-%d %H:%M'),
        'image_url':      image_url,   # NEW: photo path or None
    }


@app.route('/add_lost', methods=['POST'])
@login_required
def add_lost():
    image_url = save_image('image')
    item = make_item(request.form, image_url)
    if item['item_name']:
        lost_items.append(item)
        try:
            check_and_notify_matches(item, 'lost')
        except Exception as e:
            print(f"[MATCH/NOTIFY ERROR] {e}")
        return redirect('/dashboard?popup=lost')
    return redirect('/dashboard')


@app.route('/add_found', methods=['POST'])
@login_required
def add_found():
    image_url = save_image('image')
    item = make_item(request.form, image_url)
    if item['item_name']:
        found_items.append(item)
        try:
            check_and_notify_matches(item, 'found')
        except Exception as e:
            print(f"[MATCH/NOTIFY ERROR] {e}")
        return redirect('/dashboard?popup=found')
    return redirect('/dashboard')


# ── AI COMPARE ENDPOINT ───────────────────────────────────────────────────────
@app.route('/ai_compare/<lost_id>/<found_id>')
@login_required
def ai_compare_endpoint(lost_id, found_id):
    """AJAX endpoint: run AI visual comparison between a specific lost/found pair."""
    lost_item  = next((i for i in lost_items  if i['id'] == lost_id),  None)
    found_item = next((i for i in found_items if i['id'] == found_id), None)
    if not lost_item or not found_item:
        return jsonify({'error': 'Item not found'}), 404
    result = ai_compare_images(lost_item, found_item)
    if result is None:
        return jsonify({'error': 'No images available for comparison or AI error'}), 400
    return jsonify(result)


# ── DELETE ────────────────────────────────────────────────────────────────────
@app.route('/delete/<kind>/<item_id>', methods=['POST'])
@login_required
def delete_item(kind, item_id):
    global lost_items, found_items
    u = current_user()
    if kind == 'lost':
        lost_items = [i for i in lost_items
                      if not (i['id'] == item_id and (i['reported_by'] == u or is_admin()))]
    elif kind == 'found':
        found_items = [i for i in found_items
                       if not (i['id'] == item_id and (i['reported_by'] == u or is_admin()))]
    return redirect('/dashboard')


# ── CLAIM ─────────────────────────────────────────────────────────────────────
@app.route('/claim/<kind>/<item_id>', methods=['POST'])
@login_required
def claim_item(kind, item_id):
    store = lost_items if kind == 'lost' else found_items
    for item in store:
        if item['id'] == item_id:
            item['status']     = 'claimed' if item.get('status', 'open') == 'open' else 'open'
            item['claimed_by'] = current_user()
            item['claimed_at'] = datetime.now().strftime('%Y-%m-%d %H:%M')
            break
    return redirect('/dashboard')


# ── MATCH PAGE ────────────────────────────────────────────────────────────────
@app.route('/match')
@login_required
def match():
    lost_map  = {i['item_name'].lower(): i for i in lost_items}
    found_map = {i['item_name'].lower(): i for i in found_items}
    matched = [
        {'name': n, 'lost': lost_map[n], 'found': found_map[n]}
        for n in lost_map.keys() & found_map.keys()
    ]
    return render_template('match.html', matches=matched)


# ── ADMIN ─────────────────────────────────────────────────────────────────────
@app.route('/admin')
@login_required
def admin():
    if not is_admin():
        return redirect('/dashboard')
    return render_template('admin.html',
                           users=users,
                           lost=lost_items, found=found_items,
                           total=len(lost_items) + len(found_items),
                           claimed=len([i for i in lost_items + found_items
                                        if i.get('status') == 'claimed']))


@app.route('/admin/delete_user/<username>', methods=['POST'])
@login_required
def admin_delete_user(username):
    if is_admin() and username != 'admin' and username in users:
        del users[username]
    return redirect('/admin')


# ── EXPORT ────────────────────────────────────────────────────────────────────
@app.route('/export')
@login_required
def export():
    return render_template('export.html',
                           lost=lost_items, found=found_items,
                           generated=datetime.now().strftime('%Y-%m-%d %H:%M'))


if __name__ == '__main__':
    app.run(debug=True)
