from flask import Flask, render_template, redirect, url_for, request, jsonify, flash, abort
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from models import db, User, Ticket, TicketComment, Approval, OnboardingPlan, OnboardingTask, \
    OffboardingPlan, OffboardingTask, KnowledgeArticle, Notification, AuditLog, \
    OnboardingTemplate, OnboardingTemplateTask
from datetime import datetime, date, timedelta
import json

app = Flask(__name__)
app.config['SECRET_KEY'] = 'joco-hr-hub-secret-2024'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///joco_hr.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)

login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = ''

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))


# ─── Helpers ──────────────────────────────────────────────────────────────────

def add_audit(action, entity_type=None, entity_id=None, details=None):
    log = AuditLog(
        user_id=current_user.id if current_user.is_authenticated else None,
        action=action, entity_type=entity_type, entity_id=entity_id,
        details=details, ip_address=request.remote_addr
    )
    db.session.add(log)

def notify(user_id, ntype, message, link=None):
    n = Notification(user_id=user_id, type=ntype, message=message, link=link)
    db.session.add(n)

def unread_count():
    if current_user.is_authenticated:
        return Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    return 0

app.jinja_env.globals['unread_count'] = unread_count

@app.context_processor
def inject_globals():
    pending = 0
    if current_user.is_authenticated and current_user.is_manager:
        pending = Approval.query.filter_by(approver_id=current_user.id, status='pending').count()
    return dict(pending_approvals_badge=pending, now=datetime.utcnow)

STATUS_COLORS = {
    'open': 'blue', 'in_progress': 'yellow', 'pending_approval': 'purple',
    'approved': 'green', 'rejected': 'red', 'resolved': 'teal', 'closed': 'gray'
}
PRIORITY_COLORS = {'low': 'gray', 'medium': 'blue', 'high': 'orange', 'urgent': 'red'}
app.jinja_env.globals['STATUS_COLORS'] = STATUS_COLORS
app.jinja_env.globals['PRIORITY_COLORS'] = PRIORITY_COLORS


# ─── Auth ─────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return redirect(url_for('overview') if current_user.is_authenticated else url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('overview'))
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        user = User.query.filter_by(email=email, is_active=True).first()
        if user and user.check_password(password):
            login_user(user, remember=True)
            add_audit('login')
            db.session.commit()
            return redirect(url_for('overview'))
        flash('Invalid email or password', 'error')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    add_audit('logout')
    db.session.commit()
    logout_user()
    return redirect(url_for('login'))


# ─── Overview ────────────────────────────────────────────────────────────────

SLA_HOURS = {'urgent': 4, 'high': 24, 'medium': 72, 'low': 168}

@app.template_filter('time_since')
def time_since_filter(dt):
    if not dt:
        return '—'
    diff = datetime.utcnow() - dt
    s = int(diff.total_seconds())
    if s < 60: return 'Just now'
    if s < 3600: return f"{s // 60}m ago"
    if s < 86400: return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


@app.route('/overview')
@login_required
def overview():
    period = request.args.get('period', '30days')
    custom_from_str = request.args.get('from', '')
    custom_to_str = request.args.get('to', '')
    now = datetime.utcnow()

    # Date range
    if period == 'today':
        period_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        period_end = now
        period_label = 'Today'
    elif period == '7days':
        period_start = now - timedelta(days=7)
        period_end = now
        period_label = 'Last 7 Days'
    elif period == 'month':
        period_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        period_end = now
        period_label = now.strftime('%B %Y')
    elif period == 'custom' and custom_from_str and custom_to_str:
        try:
            period_start = datetime.fromisoformat(custom_from_str)
            period_end = datetime.fromisoformat(custom_to_str).replace(hour=23, minute=59, second=59)
            period_label = f"{custom_from_str} – {custom_to_str}"
        except ValueError:
            period, period_start, period_end = '30days', now - timedelta(days=30), now
            period_label = 'Last 30 Days'
    else:
        period = '30days'
        period_start = now - timedelta(days=30)
        period_end = now
        period_label = 'Last 30 Days'

    def _base_q():
        q = Ticket.query.filter(Ticket.created_at >= period_start, Ticket.created_at <= period_end)
        if not current_user.is_hr:
            q = q.filter(Ticket.requester_id == current_user.id)
        return q

    # KPIs
    total_tickets = _base_q().count()
    open_tickets = _base_q().filter(Ticket.status.in_(['open', 'in_progress'])).count()

    if current_user.is_hr:
        pending_approvals = Approval.query.filter_by(status='pending').count()
    else:
        pending_approvals = Approval.query.join(Ticket).filter(
            Ticket.requester_id == current_user.id,
            Approval.status == 'pending'
        ).count()

    resolved_q = Ticket.query.filter(
        Ticket.status == 'resolved',
        Ticket.resolved_at.isnot(None),
        Ticket.resolved_at >= period_start,
        Ticket.resolved_at <= period_end,
    )
    if not current_user.is_hr:
        resolved_q = resolved_q.filter(Ticket.requester_id == current_user.id)
    resolved_period = resolved_q.count()

    # Recent tickets
    recent_tickets = _base_q().order_by(Ticket.created_at.desc()).limit(5).all()

    # People
    active_employees = User.query.filter_by(is_active=True).count()
    active_onboarding = OnboardingPlan.query.filter_by(status='active').count()
    active_offboarding = OffboardingPlan.query.filter_by(status='active').count()

    # Category breakdown
    type_rows = db.session.query(
        Ticket.ticket_type, db.func.count(Ticket.id).label('cnt')
    ).filter(Ticket.created_at >= period_start, Ticket.created_at <= period_end)
    if not current_user.is_hr:
        type_rows = type_rows.filter(Ticket.requester_id == current_user.id)
    type_rows = type_rows.group_by(Ticket.ticket_type)\
        .order_by(db.func.count(Ticket.id).desc()).all()
    total_typed = sum(r.cnt for r in type_rows) or 1
    type_breakdown = [
        {'type': r.ticket_type or 'general', 'count': r.cnt,
         'pct': round((r.cnt / total_typed) * 100)}
        for r in type_rows
    ]

    # HR-only sections
    hr_workload = []
    unassigned_count = 0
    sla_stats = {}

    if current_user.is_hr:
        hr_users = User.query.filter(
            User.role.in_(['hr_admin', 'super_admin']), User.is_active == True
        ).order_by(User.name).all()

        for hr in hr_users:
            active_assigned = Ticket.query.filter(
                Ticket.assignee_id == hr.id,
                Ticket.status.in_(['open', 'in_progress', 'pending_approval'])
            ).all()
            overdue_ct = sum(
                1 for t in active_assigned
                if now > t.created_at + timedelta(hours=SLA_HOURS.get(t.priority, 72))
            )
            hr_workload.append({
                'id': hr.id, 'name': hr.name, 'initials': hr.initials,
                'assigned': len(active_assigned),
                'in_progress': sum(1 for t in active_assigned if t.status == 'in_progress'),
                'overdue': overdue_ct,
            })

        unassigned_count = Ticket.query.filter(
            Ticket.assignee_id == None,
            Ticket.status.in_(['open', 'in_progress'])
        ).count()

        # SLA analysis across all active tickets (not period-filtered)
        active_all = Ticket.query.filter(
            Ticket.status.in_(['open', 'in_progress', 'pending_approval'])
        ).all()
        within = approaching = overdue_sla = 0
        for t in active_all:
            sla_h = SLA_HOURS.get(t.priority, 72)
            deadline = t.created_at + timedelta(hours=sla_h)
            remaining_h = (deadline - now).total_seconds() / 3600
            if remaining_h <= 0:
                overdue_sla += 1
            elif remaining_h <= sla_h * 0.25:
                approaching += 1
            else:
                within += 1

        # Avg first response time in period
        resp_rows = db.session.query(
            Ticket.created_at.label('tc'),
            db.func.min(TicketComment.created_at).label('fr')
        ).join(TicketComment, TicketComment.ticket_id == Ticket.id)\
         .filter(Ticket.created_at >= period_start)\
         .group_by(Ticket.id, Ticket.created_at).all()

        avg_response_h = None
        if resp_rows:
            diffs = [(r.fr - r.tc).total_seconds() / 3600 for r in resp_rows]
            avg_response_h = round(sum(diffs) / len(diffs), 1)

        resolved_all = Ticket.query.filter(
            Ticket.status == 'resolved',
            Ticket.resolved_at.isnot(None),
            Ticket.created_at >= period_start
        ).all()
        avg_resolution_d = None
        if resolved_all:
            avg_resolution_d = round(
                sum((t.resolved_at - t.created_at).days for t in resolved_all) / len(resolved_all), 1
            )

        sla_stats = {
            'within': within, 'approaching': approaching, 'overdue': overdue_sla,
            'total_active': len(active_all),
            'avg_response_h': avg_response_h,
            'avg_resolution_d': avg_resolution_d,
        }

    recent_notifications = Notification.query.filter_by(user_id=current_user.id)\
        .order_by(Notification.created_at.desc()).limit(8).all()

    return render_template('overview.html',
        total_tickets=total_tickets, open_tickets=open_tickets,
        pending_approvals=pending_approvals, resolved_period=resolved_period,
        period=period, period_label=period_label,
        custom_from_str=custom_from_str, custom_to_str=custom_to_str,
        recent_tickets=recent_tickets,
        active_employees=active_employees,
        active_onboarding=active_onboarding, active_offboarding=active_offboarding,
        type_breakdown=type_breakdown,
        hr_workload=hr_workload, unassigned_count=unassigned_count,
        sla_stats=sla_stats, sla_config=SLA_HOURS,
        recent_notifications=recent_notifications,
    )


# ─── My Requests ─────────────────────────────────────────────────────────────

@app.route('/my-requests')
@login_required
def my_requests():
    status_filter = request.args.get('status', '')
    q = Ticket.query.filter_by(requester_id=current_user.id)
    if status_filter:
        q = q.filter_by(status=status_filter)
    tickets = q.order_by(Ticket.created_at.desc()).all()
    return render_template('my_requests.html', tickets=tickets, status_filter=status_filter)

@app.route('/my-requests/new', methods=['GET', 'POST'])
@login_required
def new_request():
    hr_users = User.query.filter(User.role.in_(['hr_admin', 'super_admin']), User.is_active == True).all()
    if request.method == 'POST':
        ticket = Ticket(
            title=request.form['title'],
            description=request.form.get('description'),
            ticket_type=request.form.get('ticket_type', 'general'),
            priority=request.form.get('priority', 'medium'),
            requester_id=current_user.id,
        )
        due_str = request.form.get('due_date')
        if due_str:
            ticket.due_date = date.fromisoformat(due_str)
        db.session.add(ticket)
        db.session.flush()
        ticket.generate_number()
        # Notify HR
        for hr in hr_users:
            notify(hr.id, 'ticket_created',
                   f"New ticket {ticket.ticket_number} from {current_user.name}: {ticket.title}",
                   f"/tickets/{ticket.id}")
        add_audit('create_ticket', 'ticket', ticket.id, ticket.title)
        db.session.commit()
        flash(f'Request {ticket.ticket_number} submitted successfully.', 'success')
        return redirect(url_for('my_requests'))
    return render_template('new_request.html', hr_users=hr_users)


# ─── Ticket Management ───────────────────────────────────────────────────────

@app.route('/tickets')
@login_required
def tickets():
    status_filter = request.args.get('status', '')
    type_filter = request.args.get('type', '')
    priority_filter = request.args.get('priority', '')
    search = request.args.get('q', '')

    q = Ticket.query
    if not current_user.is_hr:
        q = q.filter_by(requester_id=current_user.id)
    if status_filter:
        q = q.filter_by(status=status_filter)
    if type_filter:
        q = q.filter_by(ticket_type=type_filter)
    if priority_filter:
        q = q.filter_by(priority=priority_filter)
    if search:
        q = q.filter(Ticket.title.ilike(f'%{search}%'))

    all_tickets = q.order_by(Ticket.created_at.desc()).all()
    hr_users = User.query.filter(User.role.in_(['hr_admin', 'super_admin']), User.is_active == True).all()
    return render_template('tickets.html', tickets=all_tickets, hr_users=hr_users,
        status_filter=status_filter, type_filter=type_filter,
        priority_filter=priority_filter, search=search)

@app.route('/tickets/<int:ticket_id>')
@login_required
def ticket_detail(ticket_id):
    ticket = Ticket.query.get_or_404(ticket_id)
    if not current_user.is_hr and ticket.requester_id != current_user.id:
        abort(403)
    comments = TicketComment.query.filter_by(ticket_id=ticket_id).order_by(TicketComment.created_at).all()
    approvals = Approval.query.filter_by(ticket_id=ticket_id).all()
    hr_users = User.query.filter(User.role.in_(['hr_admin', 'super_admin']), User.is_active == True).all()
    managers = User.query.filter(User.role.in_(['manager', 'hr_admin', 'super_admin']), User.is_active == True).all()
    return render_template('ticket_detail.html', ticket=ticket, comments=comments,
        approvals=approvals, hr_users=hr_users, managers=managers)

@app.route('/tickets/<int:ticket_id>/comment', methods=['POST'])
@login_required
def add_comment(ticket_id):
    ticket = Ticket.query.get_or_404(ticket_id)
    content = request.form.get('content', '').strip()
    is_internal = request.form.get('is_internal') == 'true'
    if not content:
        flash('Comment cannot be empty.', 'error')
        return redirect(url_for('ticket_detail', ticket_id=ticket_id))
    comment = TicketComment(ticket_id=ticket_id, user_id=current_user.id,
                            content=content, is_internal=is_internal)
    db.session.add(comment)
    # Notify requester if commenter is HR
    if current_user.is_hr and ticket.requester_id != current_user.id:
        notify(ticket.requester_id, 'comment',
               f"HR replied to your ticket {ticket.ticket_number}",
               f"/tickets/{ticket_id}")
    add_audit('add_comment', 'ticket', ticket_id)
    db.session.commit()
    flash('Comment added.', 'success')
    return redirect(url_for('ticket_detail', ticket_id=ticket_id))

@app.route('/tickets/<int:ticket_id>/update', methods=['POST'])
@login_required
def update_ticket(ticket_id):
    if not current_user.is_hr:
        abort(403)
    ticket = Ticket.query.get_or_404(ticket_id)
    old_status = ticket.status
    ticket.status = request.form.get('status', ticket.status)
    ticket.priority = request.form.get('priority', ticket.priority)
    assignee_id = request.form.get('assignee_id')
    ticket.assignee_id = int(assignee_id) if assignee_id else None
    if ticket.status == 'resolved' and old_status != 'resolved':
        ticket.resolved_at = datetime.utcnow()
    ticket.updated_at = datetime.utcnow()
    # Notify requester
    if old_status != ticket.status:
        notify(ticket.requester_id, 'ticket_updated',
               f"Your ticket {ticket.ticket_number} status changed to {ticket.status.replace('_',' ')}",
               f"/tickets/{ticket_id}")
    add_audit('update_ticket', 'ticket', ticket_id, f"status={ticket.status}")
    db.session.commit()
    flash('Ticket updated.', 'success')
    return redirect(url_for('ticket_detail', ticket_id=ticket_id))

@app.route('/tickets/<int:ticket_id>/request-approval', methods=['POST'])
@login_required
def request_approval(ticket_id):
    if not current_user.is_hr:
        abort(403)
    ticket = Ticket.query.get_or_404(ticket_id)
    approver_id = request.form.get('approver_id')
    if not approver_id:
        flash('Select an approver.', 'error')
        return redirect(url_for('ticket_detail', ticket_id=ticket_id))
    approval = Approval(ticket_id=ticket_id, approver_id=int(approver_id))
    db.session.add(approval)
    ticket.status = 'pending_approval'
    notify(int(approver_id), 'approval_needed',
           f"Approval requested for ticket {ticket.ticket_number}: {ticket.title}",
           f"/approvals/{ticket_id}")
    add_audit('request_approval', 'ticket', ticket_id)
    db.session.commit()
    flash('Approval request sent.', 'success')
    return redirect(url_for('ticket_detail', ticket_id=ticket_id))


# ─── Approvals ───────────────────────────────────────────────────────────────

@app.route('/approvals')
@login_required
def approvals():
    if current_user.role == 'employee':
        # Employees see approvals on their own tickets
        my_approvals = Approval.query.join(Ticket).filter(
            Ticket.requester_id == current_user.id
        ).order_by(Approval.created_at.desc()).all()
        return render_template('approvals.html', pending=[], my_approvals=my_approvals)
    pending = Approval.query.filter_by(approver_id=current_user.id, status='pending')\
        .order_by(Approval.created_at.desc()).all()
    history = Approval.query.filter(
        Approval.approver_id == current_user.id,
        Approval.status != 'pending'
    ).order_by(Approval.decided_at.desc()).limit(20).all()
    return render_template('approvals.html', pending=pending, history=history)

@app.route('/approvals/<int:ticket_id>', methods=['GET', 'POST'])
@login_required
def approval_detail(ticket_id):
    ticket = Ticket.query.get_or_404(ticket_id)
    approval = Approval.query.filter_by(ticket_id=ticket_id, approver_id=current_user.id,
                                        status='pending').first()
    if not approval and not current_user.is_hr:
        abort(403)
    if request.method == 'POST':
        decision = request.form.get('decision')
        comment = request.form.get('comment', '')
        if decision in ('approved', 'rejected') and approval:
            approval.status = decision
            approval.comment = comment
            approval.decided_at = datetime.utcnow()
            ticket.status = 'approved' if decision == 'approved' else 'rejected'
            notify(ticket.requester_id, 'approval_done',
                   f"Your request {ticket.ticket_number} was {decision}.",
                   f"/tickets/{ticket_id}")
            add_audit(f'approval_{decision}', 'ticket', ticket_id, comment)
            db.session.commit()
            flash(f'Request {decision}.', 'success')
            return redirect(url_for('approvals'))
    comments = TicketComment.query.filter_by(ticket_id=ticket_id).order_by(TicketComment.created_at).all()
    return render_template('approval_detail.html', ticket=ticket, approval=approval, comments=comments)


# ─── Employee Directory ───────────────────────────────────────────────────────

@app.route('/employees')
@login_required
def employees():
    dept_filter = request.args.get('department', '')
    search = request.args.get('q', '')
    q = User.query.filter_by(is_active=True)
    if dept_filter:
        q = q.filter_by(department=dept_filter)
    if search:
        q = q.filter(User.name.ilike(f'%{search}%'))
    all_users = q.order_by(User.name).all()
    departments = db.session.query(User.department).filter(
        User.is_active == True, User.department != None
    ).distinct().order_by(User.department).all()
    departments = [d[0] for d in departments if d[0]]
    return render_template('employees.html', users=all_users, departments=departments,
        dept_filter=dept_filter, search=search)

@app.route('/employees/<int:user_id>')
@login_required
def employee_detail(user_id):
    user = User.query.get_or_404(user_id)
    tickets_by = Ticket.query.filter_by(requester_id=user_id).order_by(Ticket.created_at.desc()).limit(5).all()
    return render_template('employee_detail.html', emp=user, tickets_by=tickets_by)

@app.route('/employees/new', methods=['GET', 'POST'])
@login_required
def new_employee():
    if not current_user.is_hr:
        abort(403)
    if request.method == 'POST':
        user = User(
            name=request.form['name'],
            email=request.form['email'],
            role=request.form.get('role', 'employee'),
            department=request.form.get('department'),
            job_title=request.form.get('job_title'),
            phone=request.form.get('phone'),
            location=request.form.get('location'),
        )
        start_str = request.form.get('start_date')
        if start_str:
            user.start_date = date.fromisoformat(start_str)
        user.set_password(request.form.get('password', 'Welcome@123'))
        db.session.add(user)
        add_audit('create_user', 'user', None, user.email)
        db.session.commit()
        flash(f'Employee {user.name} added.', 'success')
        return redirect(url_for('employees'))
    return render_template('new_employee.html')

@app.route('/employees/<int:user_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_employee(user_id):
    if not current_user.is_hr and current_user.id != user_id:
        abort(403)
    user = User.query.get_or_404(user_id)
    if request.method == 'POST':
        user.name = request.form.get('name', user.name)
        user.department = request.form.get('department', user.department)
        user.job_title = request.form.get('job_title', user.job_title)
        user.phone = request.form.get('phone', user.phone)
        user.location = request.form.get('location', user.location)
        if current_user.is_hr:
            user.role = request.form.get('role', user.role)
        add_audit('update_user', 'user', user_id)
        db.session.commit()
        flash('Profile updated.', 'success')
        return redirect(url_for('employee_detail', user_id=user_id))
    return render_template('edit_employee.html', emp=user)


# ─── Onboarding ───────────────────────────────────────────────────────────────

@app.route('/onboarding')
@login_required
def onboarding():
    if current_user.is_hr:
        plans = OnboardingPlan.query.order_by(OnboardingPlan.created_at.desc()).all()
    else:
        plans = OnboardingPlan.query.filter_by(employee_id=current_user.id).all()
    return render_template('onboarding.html', plans=plans)


# ─── Onboarding API ───────────────────────────────────────────────────────────

@app.route('/api/employees/<int:user_id>')
@login_required
def api_employee(user_id):
    user = User.query.get_or_404(user_id)
    manager = User.query.get(user.manager_id) if user.manager_id else None
    return jsonify({
        'id': user.id,
        'name': user.name,
        'email': user.email,
        'job_title': user.job_title or '',
        'department': user.department or '',
        'location': user.location or '',
        'manager_name': manager.name if manager else '',
        'role': user.role,
        'start_date': user.start_date.isoformat() if user.start_date else '',
        'initials': user.initials,
    })

@app.route('/api/onboarding/templates')
@login_required
def api_onboarding_templates():
    templates = OnboardingTemplate.query.filter_by(is_active=True)\
        .order_by(OnboardingTemplate.name).all()
    return jsonify([t.to_dict() for t in templates])

@app.route('/api/onboarding/templates/<int:template_id>/tasks')
@login_required
def api_template_tasks(template_id):
    template = OnboardingTemplate.query.get_or_404(template_id)
    tasks = OnboardingTemplateTask.query.filter_by(template_id=template_id)\
        .order_by(OnboardingTemplateTask.sort_order).all()
    return jsonify({
        'template': template.to_dict(),
        'tasks': [t.to_dict() for t in tasks],
    })

@app.route('/api/onboarding/check-duplicate', methods=['POST'])
@login_required
def api_check_onboarding_duplicate():
    data = request.get_json() or {}
    employee_id = data.get('employee_id')
    if not employee_id:
        return jsonify({'has_duplicate': False})
    existing = OnboardingPlan.query.filter_by(
        employee_id=int(employee_id), status='active'
    ).first()
    return jsonify({
        'has_duplicate': existing is not None,
        'plan_id': existing.id if existing else None,
    })


@app.route('/onboarding/new', methods=['GET', 'POST'])
@login_required
def new_onboarding():
    if not current_user.is_hr:
        abort(403)

    if request.method == 'POST':
        emp_id = request.form.get('employee_id', '').strip()
        start_str = request.form.get('start_date', '').strip()
        template_id = request.form.get('template_id', '').strip()
        tasks_json_str = request.form.get('tasks_json', '[]')
        notes = request.form.get('notes', '').strip()
        is_draft = request.form.get('is_draft') == 'true'
        override_duplicate = request.form.get('override_duplicate') == 'true'

        # Validation
        errors = []
        if not emp_id:
            errors.append('Please select an employee.')
        if not start_str:
            errors.append('Please choose a start date.')
        if not template_id:
            errors.append('Please select an onboarding template.')

        # Duplicate guard
        if emp_id and not override_duplicate and not is_draft:
            existing = OnboardingPlan.query.filter_by(
                employee_id=int(emp_id), status='active'
            ).first()
            if existing:
                errors.append(
                    f'An active onboarding plan already exists for this employee '
                    f'(Plan #{existing.id}). Check "Override" to create an additional plan.'
                )

        if errors:
            for e in errors:
                flash(e, 'error')
            employees_list = User.query.filter_by(is_active=True).order_by(User.name).all()
            templates = OnboardingTemplate.query.filter_by(is_active=True).order_by(OnboardingTemplate.name).all()
            employees_json = json.dumps([e.to_dict() for e in employees_list])
            return render_template('new_onboarding.html',
                employees=employees_list, templates=templates,
                employees_json=employees_json, form_data=request.form)

        # Build plan
        start_date = date.fromisoformat(start_str)
        plan = OnboardingPlan(
            employee_id=int(emp_id),
            start_date=start_date,
            created_by_id=current_user.id,
            status='draft' if is_draft else 'active',
            notes=notes or None,
        )
        db.session.add(plan)
        db.session.flush()

        # Build tasks from submitted JSON
        try:
            submitted_tasks = json.loads(tasks_json_str)
        except (ValueError, TypeError):
            submitted_tasks = []

        for i, td in enumerate(submitted_tasks):
            day_offset = int(td.get('day_offset', 0))
            task = OnboardingTask(
                plan_id=plan.id,
                task_name=td.get('task_name', 'Task').strip() or 'Task',
                category=td.get('category') or 'general',
                priority=td.get('priority') or 'medium',
                sort_order=i,
                status='pending',
                due_date=start_date + timedelta(days=day_offset),
            )
            db.session.add(task)

        notify(int(emp_id), 'ticket_created',
               'Your onboarding plan has been created.',
               f'/onboarding/{plan.id}')
        add_audit('create_onboarding', 'onboarding', plan.id,
                  f"employee_id={emp_id}, draft={is_draft}")
        db.session.commit()

        label = 'Draft saved' if is_draft else 'Onboarding plan created'
        flash(f'{label} for {plan.employee.name}.', 'success')
        return redirect(url_for('onboarding_detail', plan_id=plan.id))

    # GET
    employees_list = User.query.filter_by(is_active=True).order_by(User.name).all()
    templates = OnboardingTemplate.query.filter_by(is_active=True).order_by(OnboardingTemplate.name).all()
    employees_json = json.dumps([e.to_dict() for e in employees_list])
    return render_template('new_onboarding.html',
        employees=employees_list, templates=templates,
        employees_json=employees_json, form_data={})

@app.route('/onboarding/<int:plan_id>')
@login_required
def onboarding_detail(plan_id):
    plan = OnboardingPlan.query.get_or_404(plan_id)
    if not current_user.is_hr and plan.employee_id != current_user.id:
        abort(403)
    tasks = OnboardingTask.query.filter_by(plan_id=plan_id).order_by(OnboardingTask.sort_order).all()
    hr_users = User.query.filter(User.role.in_(['hr_admin', 'super_admin']), User.is_active == True).all()
    return render_template('onboarding_detail.html', plan=plan, tasks=tasks, hr_users=hr_users)

@app.route('/onboarding/task/<int:task_id>/toggle', methods=['POST'])
@login_required
def toggle_onboarding_task(task_id):
    task = OnboardingTask.query.get_or_404(task_id)
    plan = task.plan
    if not current_user.is_hr and plan.employee_id != current_user.id:
        abort(403)
    task.status = 'completed' if task.status != 'completed' else 'pending'
    if plan.progress == 100:
        plan.status = 'completed'
    db.session.commit()
    return jsonify({'status': task.status, 'progress': plan.progress})


# ─── Offboarding ──────────────────────────────────────────────────────────────

@app.route('/offboarding')
@login_required
def offboarding():
    if current_user.is_hr:
        plans = OffboardingPlan.query.order_by(OffboardingPlan.created_at.desc()).all()
    else:
        plans = OffboardingPlan.query.filter_by(employee_id=current_user.id).all()
    return render_template('offboarding.html', plans=plans)

@app.route('/offboarding/new', methods=['GET', 'POST'])
@login_required
def new_offboarding():
    if not current_user.is_hr:
        abort(403)
    employees_list = User.query.filter_by(is_active=True).order_by(User.name).all()
    if request.method == 'POST':
        emp_id = int(request.form['employee_id'])
        last_str = request.form.get('last_date')
        plan = OffboardingPlan(
            employee_id=emp_id,
            last_date=date.fromisoformat(last_str) if last_str else None,
            reason=request.form.get('reason', 'resignation'),
            created_by_id=current_user.id,
            notes=request.form.get('notes')
        )
        db.session.add(plan)
        db.session.flush()
        default_tasks = [
            ('Resignation acceptance letter', 'hr_docs', 0),
            ('Knowledge transfer documentation', 'handover', 1),
            ('Revoke system access', 'it_setup', 2),
            ('Return equipment', 'equipment', 3),
            ('Final payroll processing', 'hr_docs', 4),
            ('Exit interview', 'hr_docs', 5),
            ('Benefits termination', 'hr_docs', 6),
            ('Reference letter (if applicable)', 'hr_docs', 7),
        ]
        for name, cat, order in default_tasks:
            t = OffboardingTask(plan_id=plan.id, task_name=name, category=cat, sort_order=order)
            db.session.add(t)
        add_audit('create_offboarding', 'offboarding', plan.id)
        db.session.commit()
        flash('Offboarding plan created.', 'success')
        return redirect(url_for('offboarding_detail', plan_id=plan.id))
    return render_template('new_offboarding.html', employees=employees_list)

@app.route('/offboarding/<int:plan_id>')
@login_required
def offboarding_detail(plan_id):
    plan = OffboardingPlan.query.get_or_404(plan_id)
    if not current_user.is_hr and plan.employee_id != current_user.id:
        abort(403)
    tasks = OffboardingTask.query.filter_by(plan_id=plan_id).order_by(OffboardingTask.sort_order).all()
    return render_template('offboarding_detail.html', plan=plan, tasks=tasks)

@app.route('/offboarding/task/<int:task_id>/toggle', methods=['POST'])
@login_required
def toggle_offboarding_task(task_id):
    task = OffboardingTask.query.get_or_404(task_id)
    if not current_user.is_hr:
        abort(403)
    task.status = 'completed' if task.status != 'completed' else 'pending'
    plan = task.plan
    if plan.progress == 100:
        plan.status = 'completed'
    db.session.commit()
    return jsonify({'status': task.status, 'progress': plan.progress})


# ─── Knowledge Base ───────────────────────────────────────────────────────────

@app.route('/knowledge')
@login_required
def knowledge():
    category = request.args.get('category', '')
    search = request.args.get('q', '')
    q = KnowledgeArticle.query.filter_by(is_published=True)
    if category:
        q = q.filter_by(category=category)
    if search:
        q = q.filter(KnowledgeArticle.title.ilike(f'%{search}%'))
    articles = q.order_by(KnowledgeArticle.updated_at.desc()).all()
    categories = db.session.query(KnowledgeArticle.category).filter(
        KnowledgeArticle.is_published == True
    ).distinct().order_by(KnowledgeArticle.category).all()
    categories = [c[0] for c in categories if c[0]]
    return render_template('knowledge.html', articles=articles, categories=categories,
        category=category, search=search)

@app.route('/knowledge/<int:article_id>')
@login_required
def knowledge_detail(article_id):
    article = KnowledgeArticle.query.get_or_404(article_id)
    if not article.is_published and not current_user.is_hr:
        abort(403)
    article.views += 1
    db.session.commit()
    related = KnowledgeArticle.query.filter(
        KnowledgeArticle.category == article.category,
        KnowledgeArticle.id != article_id,
        KnowledgeArticle.is_published == True
    ).limit(3).all()
    return render_template('knowledge_detail.html', article=article, related=related)

@app.route('/knowledge/new', methods=['GET', 'POST'])
@login_required
def new_article():
    if not current_user.is_hr:
        abort(403)
    if request.method == 'POST':
        article = KnowledgeArticle(
            title=request.form['title'],
            content=request.form['content'],
            category=request.form.get('category'),
            author_id=current_user.id,
            is_published=request.form.get('publish') == 'true'
        )
        db.session.add(article)
        add_audit('create_article', 'knowledge', None, article.title)
        db.session.commit()
        flash('Article saved.', 'success')
        return redirect(url_for('knowledge'))
    return render_template('new_article.html')

@app.route('/knowledge/<int:article_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_article(article_id):
    if not current_user.is_hr:
        abort(403)
    article = KnowledgeArticle.query.get_or_404(article_id)
    if request.method == 'POST':
        article.title = request.form['title']
        article.content = request.form['content']
        article.category = request.form.get('category')
        article.is_published = request.form.get('publish') == 'true'
        article.updated_at = datetime.utcnow()
        db.session.commit()
        flash('Article updated.', 'success')
        return redirect(url_for('knowledge_detail', article_id=article_id))
    return render_template('edit_article.html', article=article)


# ─── Reports ─────────────────────────────────────────────────────────────────

@app.route('/reports')
@login_required
def reports():
    if not current_user.is_hr:
        abort(403)
    # Ticket status breakdown
    statuses = db.session.query(Ticket.status, db.func.count(Ticket.id)).group_by(Ticket.status).all()
    status_data = {s: c for s, c in statuses}

    # Tickets by type
    types = db.session.query(Ticket.ticket_type, db.func.count(Ticket.id)).group_by(Ticket.ticket_type).all()
    type_data = {t: c for t, c in types if t}

    # Tickets by department
    dept_data = db.session.query(User.department, db.func.count(Ticket.id))\
        .join(Ticket, Ticket.requester_id == User.id)\
        .group_by(User.department).order_by(db.func.count(Ticket.id).desc()).limit(8).all()

    # Monthly ticket volume (last 6 months)
    monthly = []
    for i in range(5, -1, -1):
        d = datetime.utcnow().replace(day=1) - timedelta(days=i*30)
        start = d.replace(day=1)
        if d.month == 12:
            end = d.replace(year=d.year+1, month=1, day=1)
        else:
            end = d.replace(month=d.month+1, day=1)
        count = Ticket.query.filter(Ticket.created_at >= start, Ticket.created_at < end).count()
        monthly.append({'month': start.strftime('%b %Y'), 'count': count})

    # Avg resolution time
    resolved = Ticket.query.filter(
        Ticket.status == 'resolved', Ticket.resolved_at != None
    ).all()
    if resolved:
        avg_days = sum((t.resolved_at - t.created_at).days for t in resolved) / len(resolved)
    else:
        avg_days = 0

    total_employees = User.query.filter_by(is_active=True).count()
    audit_logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(20).all()

    return render_template('reports.html',
        status_data=status_data, type_data=type_data, dept_data=dept_data,
        monthly=monthly, avg_days=round(avg_days, 1),
        total_employees=total_employees, audit_logs=audit_logs,
        total_tickets=Ticket.query.count(),
        resolved_tickets=Ticket.query.filter_by(status='resolved').count(),
        pending_tickets=Ticket.query.filter(Ticket.status.in_(['open','in_progress'])).count(),
    )


# ─── Notifications API ────────────────────────────────────────────────────────

@app.route('/api/notifications/mark-read', methods=['POST'])
@login_required
def mark_notifications_read():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({'is_read': True})
    db.session.commit()
    return jsonify({'ok': True})

@app.route('/api/notifications')
@login_required
def get_notifications():
    notifs = Notification.query.filter_by(user_id=current_user.id)\
        .order_by(Notification.created_at.desc()).limit(10).all()
    return jsonify([{
        'id': n.id, 'message': n.message, 'link': n.link,
        'is_read': n.is_read, 'created_at': n.created_at.isoformat()
    } for n in notifs])

@app.route('/profile')
@login_required
def profile():
    return render_template('profile.html', user=current_user)

@app.route('/profile/change-password', methods=['POST'])
@login_required
def change_password():
    current_pw = request.form.get('current_password')
    new_pw = request.form.get('new_password')
    if not current_user.check_password(current_pw):
        flash('Current password is incorrect.', 'error')
        return redirect(url_for('profile'))
    current_user.set_password(new_pw)
    db.session.commit()
    flash('Password updated.', 'success')
    return redirect(url_for('profile'))


# ─── Database Init + Seed ─────────────────────────────────────────────────────

def seed_database():
    if User.query.count() > 0:
        return

    from datetime import date

    # Users
    users_data = [
        ('Sarah Chen', 'sarah.chen@joco.com', 'super_admin', 'Human Resources', 'VP of People', '+1 415-555-0101', 'San Francisco, CA'),
        ('Marcus Williams', 'marcus.w@joco.com', 'hr_admin', 'Human Resources', 'HR Manager', '+1 415-555-0102', 'San Francisco, CA'),
        ('Priya Patel', 'priya.p@joco.com', 'hr_admin', 'Human Resources', 'HR Specialist', '+1 415-555-0103', 'San Francisco, CA'),
        ('James Rodriguez', 'james.r@joco.com', 'manager', 'Engineering', 'Engineering Manager', '+1 415-555-0104', 'Austin, TX'),
        ('Emily Thompson', 'emily.t@joco.com', 'manager', 'Sales', 'Sales Director', '+1 415-555-0105', 'New York, NY'),
        ('Alex Kim', 'alex.k@joco.com', 'employee', 'Engineering', 'Senior Engineer', '+1 415-555-0106', 'Austin, TX'),
        ('Jordan Lee', 'jordan.l@joco.com', 'employee', 'Engineering', 'Software Engineer', '+1 415-555-0107', 'Remote'),
        ('Morgan Davis', 'morgan.d@joco.com', 'employee', 'Sales', 'Account Executive', '+1 415-555-0108', 'New York, NY'),
        ('Casey Brown', 'casey.b@joco.com', 'employee', 'Marketing', 'Marketing Coordinator', '+1 415-555-0109', 'San Francisco, CA'),
        ('Taylor Wilson', 'taylor.w@joco.com', 'employee', 'Operations', 'Operations Analyst', '+1 415-555-0110', 'Chicago, IL'),
        ('Riley Martinez', 'riley.m@joco.com', 'employee', 'Product', 'Product Designer', '+1 415-555-0111', 'San Francisco, CA'),
        ('Sam Johnson', 'sam.j@joco.com', 'employee', 'Finance', 'Financial Analyst', '+1 415-555-0112', 'Chicago, IL'),
    ]

    created_users = []
    start_dates = [
        date(2021, 3, 15), date(2021, 6, 1), date(2022, 1, 10),
        date(2021, 8, 20), date(2022, 3, 7), date(2022, 5, 15),
        date(2023, 2, 1), date(2022, 11, 14), date(2023, 6, 5),
        date(2023, 1, 23), date(2022, 9, 12), date(2023, 4, 3),
    ]
    for i, (name, email, role, dept, title, phone, loc) in enumerate(users_data):
        u = User(name=name, email=email, role=role, department=dept,
                 job_title=title, phone=phone, location=loc,
                 start_date=start_dates[i], is_active=True)
        u.set_password('password123')
        db.session.add(u)
        created_users.append(u)

    db.session.flush()

    # Tickets
    ticket_data = [
        ('PTO Request – Thanksgiving Week', 'Requesting PTO from Nov 27–29 for Thanksgiving travel.', 'pto', 'approved', 'low', 6),
        ('Laptop Upgrade Request', 'Current MacBook Pro is 4 years old and struggling with new dev tools. Requesting upgrade.', 'equipment', 'in_progress', 'medium', 7),
        ('Payroll Discrepancy – October', 'My October paycheck appears to be missing overtime hours worked on the 14th and 15th.', 'payroll', 'open', 'high', 8),
        ('Work From Home Policy Clarification', 'Seeking clarification on the updated WFH policy effective Q4 2024.', 'general', 'resolved', 'low', 9),
        ('Benefits Enrollment Question', 'Need help understanding dental plan options during open enrollment.', 'benefits', 'open', 'medium', 10),
        ('Team Offsite Planning Support', 'Need HR support for planning Q1 team offsite, including budget approvals.', 'general', 'in_progress', 'medium', 4),
        ('New Hire Equipment Request', 'Requesting standard equipment setup for new team member starting Jan 2.', 'equipment', 'pending_approval', 'medium', 4),
        ('Sick Leave – Extended Medical', 'Requesting extended sick leave for planned surgery and recovery.', 'leave', 'pending_approval', 'high', 6),
        ('Performance Review Scheduling', 'Request to schedule Q4 performance review meetings for my team.', 'general', 'open', 'low', 4),
        ('Expense Reimbursement Inquiry', 'Questions about reimbursement timeline for November conference expenses.', 'general', 'resolved', 'low', 11),
    ]

    for i, (title, desc, ttype, status, priority, req_idx) in enumerate(ticket_data):
        t = Ticket(
            title=title, description=desc, ticket_type=ttype, status=status,
            priority=priority, requester_id=created_users[req_idx - 1].id,
            assignee_id=created_users[1].id,
            created_at=datetime.utcnow() - timedelta(days=len(ticket_data)-i),
            due_date=date.today() + timedelta(days=7+i*2)
        )
        if status == 'resolved':
            t.resolved_at = datetime.utcnow() - timedelta(days=1)
        db.session.add(t)
        db.session.flush()
        t.generate_number()

    db.session.flush()

    # Approvals
    all_tickets = Ticket.query.all()
    pending_t = next((t for t in all_tickets if t.status == 'pending_approval'), None)
    if pending_t:
        a = Approval(ticket_id=pending_t.id, approver_id=created_users[0].id)
        db.session.add(a)

    # Onboarding plans
    plan1 = OnboardingPlan(
        employee_id=created_users[8].id,
        start_date=date.today() - timedelta(days=5),
        created_by_id=created_users[1].id,
        status='active',
        notes='Standard onboarding for Marketing team member.'
    )
    db.session.add(plan1)
    db.session.flush()
    onb_tasks = [
        ('Send welcome email & first-day agenda', 'hr_docs', 0, 'completed'),
        ('Prepare MacBook Pro + accessories', 'it_setup', 1, 'completed'),
        ('Create JOCO email & Slack account', 'it_setup', 2, 'completed'),
        ('Share benefits enrollment guide', 'hr_docs', 3, 'in_progress'),
        ('Introduction to team & leadership', 'intro', 4, 'pending'),
        ('Enroll in JOCO Learning LMS', 'training', 5, 'pending'),
        ('Role-specific product walkthrough', 'training', 6, 'pending'),
        ('30-day check-in with manager', 'intro', 7, 'pending'),
    ]
    for name, cat, order, st in onb_tasks:
        task = OnboardingTask(plan_id=plan1.id, task_name=name, category=cat,
                              sort_order=order, status=st,
                              assigned_to_id=created_users[2].id)
        db.session.add(task)

    # Offboarding plan
    off_plan = OffboardingPlan(
        employee_id=created_users[11].id,
        last_date=date.today() + timedelta(days=14),
        reason='resignation',
        created_by_id=created_users[1].id,
        status='active',
        notes='Two-week notice received. Transition plan in progress.'
    )
    db.session.add(off_plan)
    db.session.flush()
    off_tasks = [
        ('Resignation acceptance letter issued', 'hr_docs', 0, 'completed'),
        ('Knowledge transfer documentation', 'handover', 1, 'in_progress'),
        ('Revoke system access on last day', 'it_setup', 2, 'pending'),
        ('Return company equipment', 'equipment', 3, 'pending'),
        ('Final payroll processing', 'hr_docs', 4, 'pending'),
        ('Exit interview scheduled', 'hr_docs', 5, 'pending'),
        ('Benefits termination confirmation', 'hr_docs', 6, 'pending'),
        ('Reference letter issued', 'hr_docs', 7, 'pending'),
    ]
    for name, cat, order, st in off_tasks:
        task = OffboardingTask(plan_id=off_plan.id, task_name=name, category=cat,
                               sort_order=order, status=st,
                               assigned_to_id=created_users[2].id)
        db.session.add(task)

    # Knowledge articles
    articles = [
        ('PTO & Leave Policy', 'Benefits & Leave',
         '''## PTO & Leave Policy

JOCO offers a flexible PTO policy designed to support work-life balance.

### Annual PTO Allowance
- **Years 0–2:** 15 days per year
- **Years 2–5:** 20 days per year
- **Years 5+:** 25 days per year

### How to Request PTO
1. Submit a ticket through JOCO HR Hub at least 5 business days in advance
2. Your manager will approve or decline within 2 business days
3. HR will update your records upon approval

### Sick Leave
Employees receive 10 days of paid sick leave per year. Unused sick days do not roll over.

### Bereavement Leave
Up to 5 days of paid leave for immediate family members.

### Parental Leave
16 weeks fully paid for primary caregivers. 4 weeks for secondary caregivers.'''),

        ('Remote Work Policy', 'Workplace',
         '''## Remote Work Policy

JOCO operates on a hybrid-first model, trusting employees to do their best work.

### Standard Policy
- **Hybrid employees:** Minimum 2 days per week in-office
- **Remote employees:** Fully remote with quarterly in-person sprints

### Eligibility
Employees must have completed at least 90 days with JOCO before transitioning to fully remote.

### Equipment & Stipend
Remote employees receive a $1,500 home office setup stipend and $50/month internet allowance.

### Expectations
- Be available during core hours: 10am–3pm local time
- Attend all required team meetings
- Keep Slack status updated'''),

        ('Benefits Overview', 'Benefits & Leave',
         '''## Benefits Overview

JOCO offers a comprehensive benefits package for all full-time employees.

### Health Insurance
- **Medical:** United Healthcare (3 plans available)
- **Dental:** Delta Dental
- **Vision:** VSP

JOCO covers 100% of employee premiums and 60% of dependent premiums.

### 401(k)
- 4% employer match, vested immediately
- Administered through Fidelity

### Additional Benefits
- $500/year wellness stipend
- $1,000/year professional development budget
- Monthly commuter benefits up to $300
- Mental health support through Calm + Headspace subscription'''),

        ('Performance Review Process', 'People & Development',
         '''## Performance Review Process

JOCO conducts semi-annual performance reviews in June and December.

### Review Cycle
1. **Self-Assessment** – Employees complete a self-review form 2 weeks before review date
2. **Manager Review** – Managers submit feedback within 1 week
3. **Calibration** – HR and senior leadership align on ratings
4. **Review Meeting** – 1:1 with manager to discuss outcomes

### Rating Scale
- **Exceeds Expectations** – Top 10%
- **Meets Expectations** – Core performers (~70%)
- **Developing** – Employees receiving coaching
- **Below Expectations** – Performance improvement plan required

### Compensation Impact
Merit increases are tied to performance reviews, effective the first of the month following review completion.'''),

        ('Expense Reimbursement', 'Finance & Operations',
         '''## Expense Reimbursement Policy

### Eligible Expenses
- Business travel (airfare, hotel, ground transport)
- Client entertainment (pre-approved, max $150/person)
- Conference fees and professional development
- Home office equipment (remote employees)

### Submission Process
1. Keep all receipts (physical or digital)
2. Submit expenses within 30 days of incurring them via JOCO HR Hub
3. Include business justification for each expense
4. Expenses over $500 require manager pre-approval

### Reimbursement Timeline
Approved expenses are reimbursed within 2 pay cycles (up to 30 days).

### Non-Reimbursable Expenses
- Personal meals (unless traveling)
- Alcohol (except at approved client events)
- Personal subscriptions'''),

        ('IT & Equipment Policy', 'IT & Operations',
         '''## IT & Equipment Policy

### Standard Equipment
All full-time employees receive:
- MacBook Pro (14" or 16" based on role)
- External monitor
- Keyboard, mouse, webcam
- Noise-cancelling headset

### Software & Access
IT will provision accounts for all standard tools within 24 hours of start date, including:
- Google Workspace (email, Drive, Meet)
- Slack
- Jira / Linear
- 1Password
- JOCO HR Hub

### Equipment Return
Equipment must be returned within 5 business days of last day of employment.

### IT Support
Submit an IT ticket through the HR Hub or email it@joco.com for assistance.'''),
    ]

    for title, category, content in articles:
        a = KnowledgeArticle(title=title, category=category, content=content,
                             author_id=created_users[0].id, is_published=True,
                             views=0)
        db.session.add(a)

    # Notifications for HR users
    notify(created_users[0].id, 'ticket_created', 'New equipment request submitted by Jordan Lee', '/tickets/2')
    notify(created_users[0].id, 'approval_needed', 'Approval required: Sick Leave Extended Medical', '/approvals/8')
    notify(created_users[1].id, 'ticket_created', 'Payroll discrepancy reported by Morgan Davis', '/tickets/3')
    notify(created_users[5].id, 'ticket_updated', 'Your PTO request has been approved', '/tickets/1')

    db.session.commit()
    print("Database seeded successfully.")


def seed_templates():
    if OnboardingTemplate.query.count() > 0:
        return

    templates_data = [
        {
            'name': 'Standard Onboarding',
            'type': 'standard',
            'description': 'The default onboarding plan for most new hires. '
                           'Covers HR paperwork, IT setup, team introductions and a 30-day check-in.',
            'tasks': [
                ('Send welcome email & first-day agenda', 'hr_docs',  'HR',      -2,  'medium', 0),
                ('Prepare workstation & accessories',     'it_setup', 'IT',      -1,  'high',   1),
                ('Provision email, Slack & system access','it_setup', 'IT',       0,  'high',   2),
                ('HR paperwork & contract signing',       'hr_docs',  'HR',       0,  'high',   3),
                ('Share benefits enrollment guide',       'hr_docs',  'HR',       1,  'medium', 4),
                ('Team & leadership introductions',       'intro',    'Manager',  1,  'medium', 5),
                ('Role-specific product walkthrough',     'training', 'Manager',  3,  'medium', 6),
                ('30-day manager check-in',               'intro',    'Manager', 30,  'low',    7),
            ],
        },
        {
            'name': 'Corporate Onboarding',
            'type': 'corporate',
            'description': 'A comprehensive onboarding track for director-level and above. '
                           'Includes executive briefings, 90-day goal setting and compliance training.',
            'tasks': [
                ('Welcome package & offer confirmation',         'hr_docs',  'HR',       -5,  'medium', 0),
                ('Prepare workstation, badges & parking',        'it_setup', 'IT',       -2,  'high',   1),
                ('Provision all system accounts & access',       'it_setup', 'IT',        0,  'high',   2),
                ('HR paperwork, NDA & contract review',          'hr_docs',  'HR',        0,  'high',   3),
                ('IT security & acceptable-use policy briefing', 'training', 'IT',        0,  'high',   4),
                ('Benefits enrollment & 401(k) election',        'hr_docs',  'HR',        1,  'medium', 5),
                ('Executive team introduction',                  'intro',    'Manager',   1,  'medium', 6),
                ('Department overview presentation',             'intro',    'Manager',   2,  'medium', 7),
                ('Compliance & code-of-conduct training',        'training', 'HR',        5,  'high',   8),
                ('90-day goals & OKR alignment',                 'intro',    'Manager',   7,  'medium', 9),
                ('30-day performance feedback session',          'intro',    'Manager',  30,  'medium', 10),
                ('90-day performance check-in',                  'intro',    'Manager',  90,  'low',    11),
            ],
        },
        {
            'name': 'Operations Onboarding',
            'type': 'operations',
            'description': 'Streamlined onboarding for warehouse, logistics and operations roles. '
                           'Prioritises safety briefings, equipment setup and floor orientation.',
            'tasks': [
                ('Safety briefing preparation & materials', 'hr_docs',   'HR',      -1,  'high',   0),
                ('Issue PPE, uniform & access badge',       'equipment', 'Manager',  0,  'high',   1),
                ('System access & timekeeping setup',       'it_setup',  'IT',       0,  'high',   2),
                ('Safety orientation & tour',               'training',  'Manager',  0,  'high',   3),
                ('Team & floor walkthrough',                'intro',     'Manager',  0,  'medium', 4),
                ('30-day performance check-in',             'intro',     'Manager', 30,  'medium', 5),
            ],
        },
        {
            'name': 'Custom',
            'type': 'custom',
            'description': 'Start with a blank slate and build a fully customised onboarding plan '
                           'by adding and arranging tasks manually.',
            'tasks': [],
        },
    ]

    for tdata in templates_data:
        tmpl = OnboardingTemplate(
            name=tdata['name'],
            type=tdata['type'],
            description=tdata['description'],
            is_active=True,
        )
        db.session.add(tmpl)
        db.session.flush()
        for (task_name, category, assigned_role, day_offset, priority, sort_order) in tdata['tasks']:
            task = OnboardingTemplateTask(
                template_id=tmpl.id,
                task_name=task_name,
                category=category,
                assigned_role=assigned_role,
                day_offset=day_offset,
                priority=priority,
                sort_order=sort_order,
            )
            db.session.add(task)

    db.session.commit()
    print("Templates seeded successfully.")


if __name__ == '__main__':
    import os
    with app.app_context():
        db.create_all()
        seed_database()
        seed_templates()
    port = int(os.environ.get('PORT', 5050))
    app.run(host='0.0.0.0', port=port, debug=False)
