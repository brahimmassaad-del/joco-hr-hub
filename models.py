from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime

db = SQLAlchemy()

class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256))
    role = db.Column(db.String(20), default='employee')  # employee, manager, hr_admin, super_admin
    department = db.Column(db.String(80))
    job_title = db.Column(db.String(100))
    phone = db.Column(db.String(30))
    location = db.Column(db.String(100))
    start_date = db.Column(db.Date)
    is_active = db.Column(db.Boolean, default=True)
    manager_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    tickets_submitted = db.relationship('Ticket', foreign_keys='Ticket.requester_id', backref='requester', lazy='dynamic')
    tickets_assigned = db.relationship('Ticket', foreign_keys='Ticket.assignee_id', backref='assignee', lazy='dynamic')
    approvals = db.relationship('Approval', foreign_keys='Approval.approver_id', backref='approver', lazy='dynamic')
    notifications = db.relationship('Notification', backref='user', lazy='dynamic')
    direct_reports = db.relationship('User', backref=db.backref('manager', remote_side=[id]), lazy='dynamic')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method='pbkdf2:sha256')

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def initials(self):
        parts = self.name.split()
        return ''.join(p[0].upper() for p in parts[:2])

    @property
    def is_hr(self):
        return self.role in ('hr_admin', 'super_admin')

    @property
    def is_manager(self):
        return self.role in ('manager', 'hr_admin', 'super_admin')

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'email': self.email,
            'role': self.role,
            'department': self.department,
            'job_title': self.job_title,
            'phone': self.phone,
            'location': self.location,
            'start_date': self.start_date.isoformat() if self.start_date else None,
            'is_active': self.is_active,
            'initials': self.initials,
        }


class Ticket(db.Model):
    __tablename__ = 'tickets'
    id = db.Column(db.Integer, primary_key=True)
    ticket_number = db.Column(db.String(20), unique=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    ticket_type = db.Column(db.String(50))  # leave, pto, equipment, payroll, benefits, general, onboarding, offboarding
    status = db.Column(db.String(30), default='open')  # open, in_progress, pending_approval, approved, rejected, resolved, closed
    priority = db.Column(db.String(20), default='medium')  # low, medium, high, urgent
    requester_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)
    tags = db.Column(db.String(200))

    comments = db.relationship('TicketComment', backref='ticket', lazy='dynamic', cascade='all, delete-orphan')
    approvals = db.relationship('Approval', backref='ticket', lazy='dynamic', cascade='all, delete-orphan')

    def generate_number(self):
        self.ticket_number = f"HR-{self.id:04d}"

    def to_dict(self):
        return {
            'id': self.id,
            'ticket_number': self.ticket_number,
            'title': self.title,
            'description': self.description,
            'ticket_type': self.ticket_type,
            'status': self.status,
            'priority': self.priority,
            'requester': self.requester.name if self.requester else None,
            'requester_id': self.requester_id,
            'assignee': self.assignee.name if self.assignee else None,
            'assignee_id': self.assignee_id,
            'due_date': self.due_date.isoformat() if self.due_date else None,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
            'comment_count': self.comments.count(),
        }


class TicketComment(db.Model):
    __tablename__ = 'ticket_comments'
    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey('tickets.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    content = db.Column(db.Text, nullable=False)
    is_internal = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    author = db.relationship('User', backref='comments')


class Approval(db.Model):
    __tablename__ = 'approvals'
    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey('tickets.id'), nullable=False)
    approver_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    status = db.Column(db.String(20), default='pending')  # pending, approved, rejected
    comment = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    decided_at = db.Column(db.DateTime, nullable=True)


class OnboardingPlan(db.Model):
    __tablename__ = 'onboarding_plans'
    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    start_date = db.Column(db.Date)
    status = db.Column(db.String(20), default='active')  # active, completed, cancelled
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    notes = db.Column(db.Text)

    employee = db.relationship('User', foreign_keys=[employee_id], backref='onboarding_plans')
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    tasks = db.relationship('OnboardingTask', backref='plan', lazy='dynamic', cascade='all, delete-orphan')

    @property
    def progress(self):
        total = self.tasks.count()
        if total == 0:
            return 0
        done = self.tasks.filter_by(status='completed').count()
        return round((done / total) * 100)


class OnboardingTask(db.Model):
    __tablename__ = 'onboarding_tasks'
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('onboarding_plans.id'), nullable=False)
    task_name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    category = db.Column(db.String(50))  # it_setup, hr_docs, training, intro, access, equipment
    assigned_to_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), default='pending')  # pending, in_progress, completed, skipped
    priority = db.Column(db.String(20), default='medium')  # low, medium, high
    sort_order = db.Column(db.Integer, default=0)

    assigned_to = db.relationship('User', backref='onboarding_tasks')


class OffboardingPlan(db.Model):
    __tablename__ = 'offboarding_plans'
    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    last_date = db.Column(db.Date)
    reason = db.Column(db.String(100))  # resignation, termination, retirement, contract_end
    status = db.Column(db.String(20), default='active')
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    notes = db.Column(db.Text)

    employee = db.relationship('User', foreign_keys=[employee_id], backref='offboarding_plans')
    created_by = db.relationship('User', foreign_keys=[created_by_id])
    tasks = db.relationship('OffboardingTask', backref='plan', lazy='dynamic', cascade='all, delete-orphan')

    @property
    def progress(self):
        total = self.tasks.count()
        if total == 0:
            return 0
        done = self.tasks.filter_by(status='completed').count()
        return round((done / total) * 100)


class OffboardingTask(db.Model):
    __tablename__ = 'offboarding_tasks'
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('offboarding_plans.id'), nullable=False)
    task_name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    category = db.Column(db.String(50))
    assigned_to_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    due_date = db.Column(db.Date, nullable=True)
    status = db.Column(db.String(20), default='pending')
    sort_order = db.Column(db.Integer, default=0)

    assigned_to = db.relationship('User', backref='offboarding_tasks')


class KnowledgeArticle(db.Model):
    __tablename__ = 'knowledge_articles'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text)
    category = db.Column(db.String(80))
    author_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    views = db.Column(db.Integer, default=0)
    is_published = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    author = db.relationship('User', backref='articles')


class Notification(db.Model):
    __tablename__ = 'notifications'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    type = db.Column(db.String(40))  # ticket_created, ticket_updated, approval_needed, approval_done, comment
    message = db.Column(db.String(300))
    link = db.Column(db.String(200))
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    action = db.Column(db.String(100))
    entity_type = db.Column(db.String(50))
    entity_id = db.Column(db.Integer)
    details = db.Column(db.Text)
    ip_address = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    actor = db.relationship('User', backref='audit_logs')


class OnboardingTemplate(db.Model):
    __tablename__ = 'onboarding_templates'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    type = db.Column(db.String(30))  # standard, corporate, operations, custom
    description = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    tasks = db.relationship('OnboardingTemplateTask', backref='template',
                            lazy='dynamic', cascade='all, delete-orphan',
                            order_by='OnboardingTemplateTask.sort_order')

    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'type': self.type,
            'description': self.description,
            'task_count': self.tasks.count(),
        }


class OnboardingTemplateTask(db.Model):
    __tablename__ = 'onboarding_template_tasks'
    id = db.Column(db.Integer, primary_key=True)
    template_id = db.Column(db.Integer, db.ForeignKey('onboarding_templates.id'), nullable=False)
    task_name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    category = db.Column(db.String(50))
    assigned_role = db.Column(db.String(50))  # HR, IT, Manager, Employee – used as label only
    day_offset = db.Column(db.Integer, default=0)  # days relative to start date (negative = before)
    priority = db.Column(db.String(20), default='medium')
    sort_order = db.Column(db.Integer, default=0)

    def to_dict(self):
        return {
            'id': self.id,
            'task_name': self.task_name,
            'description': self.description or '',
            'category': self.category or 'general',
            'assigned_role': self.assigned_role or '',
            'day_offset': self.day_offset,
            'priority': self.priority or 'medium',
            'sort_order': self.sort_order,
        }
