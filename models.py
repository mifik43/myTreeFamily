from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from datetime import date, datetime, timezone

db = SQLAlchemy()


def utc_now():
    """Время UTC для существующих колонок DateTime без часового пояса."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    __table_args__ = {'sqlite_autoincrement': True}
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=True)
    surname = db.Column(db.String(100), nullable=True)
    name = db.Column(db.String(100), nullable=True)
    patronymic = db.Column(db.String(100), nullable=True)
    maiden_name = db.Column(db.String(100), nullable=True)
    gender = db.Column(db.String(1), nullable=True)
    tree_permissions = db.relationship('TreePermission', backref='user', lazy=True,
                                       order_by='TreePermission.id')
    is_confirmed = db.Column(db.Boolean, default=False)
    confirmation_token = db.Column(db.String(128), nullable=True, name='uq_user_confirmation_token')

    def get_id(self):
        if self.account and self.account.session_key:
            return f'{self.id}.{self.account.session_key}'
        return str(self.id)

    @property
    def is_active(self):
        return not (self.account and self.account.blocked)


class Tree(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    owner = db.relationship('User')
    persons = db.relationship('Person', backref='tree', lazy=True)
    permissions = db.relationship('TreePermission', backref='tree', lazy=True)
    invites = db.relationship('Invite', backref='tree', lazy=True)

    def root_persons(self):
        return Person.query.filter_by(tree_id=self.id)\
                           .filter(Person.father_id == None, Person.mother_id == None)\
                           .filter(Person.deleted_at == None)\
                           .order_by(Person.surname, Person.name).all()

class Person(db.Model):
    __tablename__ = 'person'
    __table_args__ = (
        db.Index('ix_person_duplicate_check', 'surname', 'name', 'patronymic', 'birth_year'),
        db.Index('ix_person_tree_directory', 'tree_id', 'deleted_at', 'surname', 'name', 'id'),
    )
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False)
    surname = db.Column(db.String(100), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    patronymic = db.Column(db.String(100))
    maiden_name = db.Column(db.String(100), nullable=True)
    gender = db.Column(db.String(1), nullable=False)

    birth_year = db.Column(db.Integer, nullable=True)
    birth_month = db.Column(db.Integer, nullable=True)
    birth_day = db.Column(db.Integer, nullable=True)
    birth_notes = db.Column(db.String(200), nullable=True)

    death_year = db.Column(db.Integer, nullable=True)
    death_month = db.Column(db.Integer, nullable=True)
    death_day = db.Column(db.Integer, nullable=True)
    death_notes = db.Column(db.String(200), nullable=True)

    birth_city = db.Column(db.String(200), nullable=True)
    extra_info = db.Column(db.Text, nullable=True)
    photo = db.Column(db.String(300), nullable=True)
    social_ok = db.Column(db.String(200), nullable=True)
    social_vk = db.Column(db.String(200), nullable=True)
    social_telegram = db.Column(db.String(200), nullable=True)
    social_mail = db.Column(db.String(200), nullable=True)

    deleted_at = db.Column(db.DateTime, nullable=True)

    father_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=True)
    mother_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=True)

    father = db.relationship('Person', remote_side=[id], foreign_keys=[father_id], backref='children_father')
    mother = db.relationship('Person', remote_side=[id], foreign_keys=[mother_id], backref='children_mother')
    marriages_as_husband = db.relationship('Marriage', foreign_keys='Marriage.husband_id', backref='husband', lazy=True)
    marriages_as_wife = db.relationship('Marriage', foreign_keys='Marriage.wife_id', backref='wife', lazy=True)
    sibling_links_1 = db.relationship('SiblingLink', foreign_keys='SiblingLink.person1_id', backref='person1', lazy=True)
    sibling_links_2 = db.relationship('SiblingLink', foreign_keys='SiblingLink.person2_id', backref='person2', lazy=True)
    photos = db.relationship('Photo', backref='person', lazy=True, cascade='all, delete-orphan')

    @property
    def full_name(self):
        parts = [self.surname, self.name, self.patronymic]
        return ' '.join(filter(None, parts))

    def date_input(self, event):
        return '.'.join(str(part) for part in (
            getattr(self, event + '_day'), getattr(self, event + '_month'),
            getattr(self, event + '_year')
        ) if part)

    @property
    def birth_display(self):
        if self.birth_notes:
            return self.birth_notes
        parts = []
        if self.birth_day:
            parts.append(str(self.birth_day))
        if self.birth_month:
            parts.append(str(self.birth_month))
        if self.birth_year:
            parts.append(str(self.birth_year))
        return '.'.join(parts) if parts else 'неизвестно'

    @property
    def death_display(self):
        if self.death_notes:
            return self.death_notes
        parts = []
        if self.death_day:
            parts.append(str(self.death_day))
        if self.death_month:
            parts.append(str(self.death_month))
        if self.death_year:
            parts.append(str(self.death_year))
        return '.'.join(parts) if parts else 'жив(а)'

    @property
    def birth_date_obj(self):
        if self.birth_year and self.birth_month and self.birth_day:
            try:
                return date(self.birth_year, self.birth_month, self.birth_day)
            except ValueError:
                return None
        return None

    @property
    def death_date_obj(self):
        if self.death_year and self.death_month and self.death_day:
            try:
                return date(self.death_year, self.death_month, self.death_day)
            except ValueError:
                return None
        return None

    def visible_relative(self, person):
        return person is not None and not person.is_deleted and self.tree_id == person.tree_id

    @property
    def spouses(self):
        sp = []
        for m in self.marriages_as_husband:
            sp.append(m.wife)
        for m in self.marriages_as_wife:
            sp.append(m.husband)
        return [p for p in sp if self.visible_relative(p)]

    @property
    def step_parents(self):
        step = []
        if self.visible_relative(self.mother):
            for m in self.mother.marriages_as_wife:
                if not m.divorce_date and m.husband_id != self.father_id:
                    step.append(m.husband)
        if self.visible_relative(self.father):
            for m in self.father.marriages_as_husband:
                if not m.divorce_date and m.wife_id != self.mother_id:
                    step.append(m.wife)
        return [p for p in step if self.visible_relative(p)]

    @property
    def siblings(self):
        sibs = set()
        if self.visible_relative(self.father):
            sibs.update(self.father.children_father)
        if self.visible_relative(self.mother):
            sibs.update(self.mother.children_mother)
        sibs.discard(self)
        for sp in self.step_parents:
            if sp.gender == 'M':
                for child in sp.children_father:
                    if child != self:
                        sibs.add(child)
            else:
                for child in sp.children_mother:
                    if child != self:
                        sibs.add(child)
        for link in self.sibling_links_1:
            if link.relation_type == 'sibling' and link.person2_id != self.id:
                sibs.add(link.person2)
        for link in self.sibling_links_2:
            if link.relation_type == 'sibling' and link.person1_id != self.id:
                sibs.add(link.person1)
        return [p for p in sibs if self.visible_relative(p)]

    @property
    def is_deleted(self):
        return self.deleted_at is not None

class Marriage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    husband_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    wife_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    marriage_date = db.Column(db.Date, nullable=True)
    divorce_date = db.Column(db.Date, nullable=True)

class SiblingLink(db.Model):
    __tablename__ = 'sibling_link'
    id = db.Column(db.Integer, primary_key=True)
    person1_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    person2_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    relation_type = db.Column(db.String(50), default='sibling')
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False)
    __table_args__ = (
        db.UniqueConstraint('person1_id', 'person2_id', name='unique_sibling_pair'),
    )

class TreePermission(db.Model):
    __tablename__ = 'tree_permission'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False)
    role = db.Column(db.String(20), default='editor')

class Invite(db.Model):
    __tablename__ = 'invite'
    id = db.Column(db.Integer, primary_key=True)
    token = db.Column(db.String(100), unique=True, nullable=False)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False)
    role = db.Column(db.String(20), default='editor')
    created_at = db.Column(db.DateTime, default=utc_now)

class Photo(db.Model):
    __tablename__ = 'photo'
    id = db.Column(db.Integer, primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    filename = db.Column(db.String(300), nullable=False)
    uploaded_at = db.Column(db.DateTime, default=utc_now)

class GeoCache(db.Model):
    __tablename__ = 'geo_cache'
    id = db.Column(db.Integer, primary_key=True)
    place_name = db.Column(db.String(300), unique=True, nullable=False)
    latitude = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)

class AuditLog(db.Model):
    __tablename__ = 'audit_log'
    id = db.Column(db.Integer, primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    action = db.Column(db.String(50), nullable=False)
    old_values = db.Column(db.Text)
    new_values = db.Column(db.Text)
    timestamp = db.Column(db.DateTime, default=utc_now)

    person = db.relationship('Person', backref='audit_logs')
    user = db.relationship('User', backref='audit_logs')

class MergeRequest(db.Model):
    __tablename__ = 'merge_request'
    id = db.Column(db.Integer, primary_key=True)
    requester_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    target_person_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    source_person_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False)
    status = db.Column(db.String(20), default='pending')
    created_at = db.Column(db.DateTime, default=utc_now)
    resolved_at = db.Column(db.DateTime, nullable=True)

    requester = db.relationship('User', backref='merge_requests')
    target_person = db.relationship('Person', foreign_keys=[target_person_id])
    source_person = db.relationship('Person', foreign_keys=[source_person_id])


class Comment(db.Model):
    __tablename__ = 'person_comment'
    id = db.Column(db.Integer, primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    author = db.relationship('User')
    person = db.relationship('Person', backref=db.backref('comments', cascade='all, delete-orphan'))


class MailSettings(db.Model):
    __tablename__ = 'mail_settings'
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    events = db.Column(db.Boolean, nullable=False, default=True)
    announcements = db.Column(db.Boolean, nullable=False, default=True)
    last_confirmation_at = db.Column(db.DateTime)
    pending_email = db.Column(db.String(120))
    change_token = db.Column(db.String(96), unique=True)
    change_expires = db.Column(db.DateTime)
    user = db.relationship('User', backref=db.backref('mail_settings', uselist=False))


class MailBatch(db.Model):
    __tablename__ = 'mail_batch'
    id = db.Column(db.String(48), primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'))
    subject = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    total = db.Column(db.Integer, nullable=False)
    accepted = db.Column(db.Integer)


class Account(db.Model):
    """Дополнительные данные аккаунта. У старых пользователей строки может не быть."""
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    blocked = db.Column(db.Boolean, nullable=False, default=False)
    session_key = db.Column(db.String(48))
    last_seen = db.Column(db.DateTime, index=True)
    verified_email = db.Column(db.String(120))
    reset_digest = db.Column(db.String(64), unique=True)
    reset_sent = db.Column(db.DateTime)
    greetings = db.Column(db.Boolean, nullable=False, default=False)
    week = db.Column(db.Boolean, nullable=False, default=False)
    tomorrow = db.Column(db.Boolean, nullable=False, default=False)
    today = db.Column(db.Boolean, nullable=False, default=False)
    anniversaries = db.Column(db.Boolean, nullable=False, default=False)
    memorials = db.Column(db.Boolean, nullable=False, default=False)
    user = db.relationship('User', backref=db.backref('account', uselist=False, lazy='selectin'))


class AdminLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    action = db.Column(db.String(300), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    actor = db.relationship('User')


class Identity(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'),
                          nullable=False, unique=True)
    person = db.relationship('Person', backref=db.backref('identity_link', uselist=False,
                                                         passive_deletes=True))
    user = db.relationship('User')


class GreetingText(db.Model):
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), primary_key=True)
    birthday = db.Column(db.Text, nullable=False)
    anniversary = db.Column(db.Text, nullable=False)


class EventDelivery(db.Model):
    key = db.Column(db.String(200), primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)


document_people = db.Table('document_people',
    db.Column('document_id', db.Integer, db.ForeignKey('document.id', ondelete='CASCADE'), primary_key=True),
    db.Column('person_id', db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True))


class Document(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False, index=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    filename = db.Column(db.String(48), nullable=False, unique=True)
    title = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(30), nullable=False)
    description = db.Column(db.Text)
    date = db.Column(db.Date)
    source = db.Column(db.String(500))
    archive = db.Column(db.String(200))
    fund = db.Column(db.String(100))
    inventory = db.Column(db.String(100))
    case_number = db.Column(db.String(100))
    private = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    people = db.relationship('Person', secondary=document_people, backref='documents')


class Notice(db.Model):
    __table_args__ = (db.Index('ix_notice_inbox', 'user_id', 'read_at', 'tree_id'),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'))
    photo_id = db.Column(db.Integer, db.ForeignKey('photo.id', ondelete='CASCADE'))
    story_id = db.Column(db.Integer, db.ForeignKey('story.id', ondelete='CASCADE'))
    kind = db.Column(db.String(20), nullable=False)
    subject = db.Column(db.String(150), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    read_at = db.Column(db.DateTime)
    tree = db.relationship('Tree')
    person = db.relationship('Person')


class PhotoInfo(db.Model):
    photo_id = db.Column(db.Integer, db.ForeignKey('photo.id', ondelete='CASCADE'), primary_key=True)
    caption = db.Column(db.String(300))
    place = db.Column(db.String(200))
    year = db.Column(db.Integer)
    photo = db.relationship('Photo', backref=db.backref('info', uselist=False, cascade='all, delete-orphan'))


class PhotoTag(db.Model):
    photo_id = db.Column(db.Integer, db.ForeignKey('photo.id', ondelete='CASCADE'), primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True)
    x = db.Column(db.Float)
    y = db.Column(db.Float)
    photo = db.relationship('Photo', backref=db.backref('tags', cascade='all, delete-orphan'))
    person = db.relationship('Person', backref=db.backref('photo_tags', cascade='all, delete-orphan'))


story_people = db.Table('story_people',
    db.Column('story_id', db.Integer, db.ForeignKey('story.id', ondelete='CASCADE'), primary_key=True),
    db.Column('person_id', db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True))


class Story(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    body = db.Column(db.Text, nullable=False)
    place = db.Column(db.String(200))
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer)
    day = db.Column(db.Integer)
    people = db.relationship('Person', secondary=story_people, backref='stories')


class GraphPosition(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True)
    x = db.Column(db.Float, nullable=False)
    y = db.Column(db.Float, nullable=False)


class Relocation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), nullable=False, index=True)
    origin = db.Column(db.String(200), nullable=False)
    destination = db.Column(db.String(200), nullable=False)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer)
    day = db.Column(db.Integer)
    note = db.Column(db.String(1000), nullable=False, default='')
    person = db.relationship('Person', backref=db.backref('relocations', cascade='all, delete-orphan'))

    @property
    def when(self):
        return '.'.join([*(f'{v:02d}' for v in (self.day, self.month) if v), f'{self.year:04d}'])


class Memory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False, default='')
    filename = db.Column(db.String(48), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    person = db.relationship('Person', backref=db.backref('memories', cascade='all, delete-orphan'))


class NewsPost(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    author = db.relationship('User')


album_photo = db.Table('album_photo',
    db.Column('album_id', db.Integer, db.ForeignKey('album.id', ondelete='CASCADE'), primary_key=True),
    db.Column('photo_id', db.Integer, db.ForeignKey('photo.id', ondelete='CASCADE'), primary_key=True))


class Album(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    photos = db.relationship('Photo', secondary=album_photo, backref='albums')


class DocumentText(db.Model):
    document_id = db.Column(db.Integer, db.ForeignKey('document.id', ondelete='CASCADE'), primary_key=True)
    content = db.Column(db.Text, nullable=False)
    document = db.relationship('Document', backref=db.backref('transcript', uselist=False,
                                                              cascade='all, delete-orphan'))


class PersonRevision(db.Model):
    audit_id = db.Column(db.Integer, db.ForeignKey('audit_log.id', ondelete='CASCADE'), primary_key=True)
    tree_id = db.Column(db.Integer, nullable=False)
    person_id = db.Column(db.Integer, nullable=False)
    before = db.Column(db.JSON, nullable=False)
    after = db.Column(db.JSON, nullable=False)
    audit = db.relationship('AuditLog', backref=db.backref('revision', uselist=False,
                                                          cascade='all, delete-orphan'))


article_people = db.Table('article_people',
    db.Column('article_id', db.Integer, db.ForeignKey('article.id', ondelete='CASCADE'), primary_key=True),
    db.Column('person_id', db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True))


class Article(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False, index=True)
    editor_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(30), nullable=False)
    body = db.Column(db.Text, nullable=False)
    source = db.Column(db.String(500), nullable=False, default='')
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    editor = db.relationship('User')
    people = db.relationship('Person', secondary=article_people, backref='articles')


class Favorite(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), primary_key=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)


class Activity(db.Model):
    __table_args__ = (db.Index('ix_activity_tree_id_id', 'tree_id', 'id'),
                      db.Index('ix_activity_user_id_id', 'user_id', 'id'))
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='SET NULL'))
    kind = db.Column(db.String(24), nullable=False)
    action = db.Column(db.String(250), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    user = db.relationship('User')
    person = db.relationship('Person')


class CardPrivacy(db.Model):
    """Отсутствие группы открывает её всем участникам, пустой список — только владельцу."""
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), primary_key=True)
    audiences = db.Column(db.JSON, nullable=False)


class FamilySubmission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id'), nullable=False, index=True)
    person_id = db.Column(db.Integer, db.ForeignKey('person.id', ondelete='CASCADE'), index=True)
    author_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    token_digest = db.Column(db.String(64), unique=True)
    status = db.Column(db.String(16), nullable=False)
    answers = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    expires_at = db.Column(db.DateTime)
    submitted_at = db.Column(db.DateTime)
    resolved_at = db.Column(db.DateTime)
    person = db.relationship('Person')
    author = db.relationship('User')

    @classmethod
    def cancel(cls, condition):
        cls.query.filter(condition, cls.status.in_(('open', 'pending'))).update(
            dict(status='revoked', answers=None, token_digest=None, resolved_at=utc_now()),
            synchronize_session=False)


class GedcomImportReceipt(db.Model):
    """One exact file once per tree; keep no uploaded data or temporary files."""
    __tablename__ = 'gedcom_import_receipt'
    tree_id = db.Column(db.Integer, db.ForeignKey('tree.id', ondelete='CASCADE'), primary_key=True)
    digest = db.Column(db.String(64), primary_key=True)
    imported_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    person_count = db.Column(db.Integer, nullable=False)
