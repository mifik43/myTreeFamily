"""Strict HTTPS and single-use questionnaire checks on synthetic SQLite/PG."""
import re
from urllib.parse import urlsplit

from models import FamilySubmission, Notice, Person, db
from test_edit_guard import edit_app

ORIGIN = 'https://family.test'
SAME = {'Referer': ORIGIN + '/'}


def csrf(response):
    match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
    assert match, response.status_code
    return match[1]


def clients(app):
    app.config.update(WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
                      SESSION_COOKIE_SECURE=True, PUBLIC_BASE_URL=ORIGIN)
    owner, editor = app.test_client(), app.test_client()
    for browser, uid in ((owner, 1), (editor, 2)):
        with browser.session_transaction(base_url=ORIGIN) as state:
            state['_user_id'] = str(uid)
            state['active_tree_id'] = 1
    return owner, editor


def link(owner, person_id=None):
    form = owner.get('/tree/submissions', base_url=ORIGIN)
    assert form.status_code == 200 and form.headers['Referrer-Policy'] == 'same-origin'
    data = dict(tree_context=1, csrf_token=csrf(form))
    if person_id is not None:
        data['person_id'] = person_id
    response = owner.post('/tree/submissions/link', base_url=ORIGIN, headers=SAME, data=data)
    assert response.status_code == 200
    assert response.headers['Referrer-Policy'] == 'no-referrer'
    assert 'no-store' in response.headers['Cache-Control']
    path = re.search(r'https://family.test(/questionnaire/[A-Za-z0-9_-]+)', response.text)[1]
    return path


def verify_open(app):
    with app.app_context():
        item = FamilySubmission.query.one()
        assert item.status == 'open' and item.answers is None and item.token_digest
        assert Notice.query.count() == 0
        assert db.session.get(Person, 1).birth_city == 'Original city'


def test_public_bearer_keeps_session_csrf_and_explicit_origin_guards(edit_app):
    owner, _ = clients(edit_app)
    path = link(owner, 1)
    visitor, other = edit_app.test_client(), edit_app.test_client()
    form = visitor.get(path, base_url=ORIGIN)
    assert form.status_code == 200
    assert form.headers['Referrer-Policy'] == 'no-referrer'
    assert 'no-store' in form.headers['Cache-Control']
    assert form.headers['X-Robots-Tag'] == 'noindex, nofollow'
    assert 'Original city' not in form.text and 'Owner secret' not in form.text
    data = dict(birth_city='Questionnaire synthetic answer', csrf_token=csrf(form))
    attempts = [
        (visitor, {}, {'birth_city':'Missing CSRF'}),
        (visitor, {}, {**data,'csrf_token':'tampered'}),
        (other, {}, data),  # correct signed token, wrong browser session
        (visitor, {'Origin':'https://foreign.invalid'}, data),
        (visitor, {'Origin':ORIGIN+':5555'}, data),
        (visitor, {'Origin':ORIGIN+'/malformed'}, data),
        (visitor, {'Referer':'https://foreign.invalid/sensitive-path'}, data),
        (visitor, {'Sec-Fetch-Site':'cross-site', 'Origin':'null'}, data),
        (visitor, {'Sec-Fetch-Site':'same-site', 'Origin':ORIGIN}, data),
    ]
    for browser, headers, payload in attempts:
        response = browser.post(path, base_url=ORIGIN, headers=headers, data=payload)
        assert response.status_code == 400
        assert response.headers['Referrer-Policy'] == 'no-referrer'
        assert 'no-store' in response.headers['Cache-Control']
        verify_open(edit_app)
    old_limit = edit_app.config['WTF_CSRF_TIME_LIMIT']
    try:
        edit_app.config['WTF_CSRF_TIME_LIMIT'] = -1
        assert visitor.post(path, base_url=ORIGIN, data=data).status_code == 400
        verify_open(edit_app)
    finally:
        edit_app.config['WTF_CSRF_TIME_LIMIT'] = old_limit
    # Strict ordinary forms remain strict even when valid tokens have no
    # Referer, whereas this private bearer page intentionally omits it.
    response = visitor.post(path, base_url=ORIGIN,
                            headers={'Origin':'null','Sec-Fetch-Site':'same-origin'}, data=data)
    assert response.status_code == 303
    assert urlsplit(response.location).path == '/questionnaire-sent'
    assert response.headers['Referrer-Policy'] == 'no-referrer'
    assert 'no-store' in response.headers['Cache-Control']
    assert visitor.get(path, base_url=ORIGIN).status_code == 410
    assert visitor.post(path, base_url=ORIGIN, data=data).status_code == 410
    with edit_app.app_context():
        item = FamilySubmission.query.one()
        assert item.status == 'pending' and item.token_digest is None
        assert db.session.get(Person, 1).birth_city == 'Original city'
        assert Notice.query.filter_by(kind='submissions').count() == 1


def test_authenticated_forms_still_require_strict_https_and_owner_scope(edit_app):
    owner, editor = clients(edit_app)
    form = editor.get('/person/1/suggest', base_url=ORIGIN)
    assert form.status_code == 200 and form.headers['Referrer-Policy'] == 'same-origin'
    data = dict(tree_context=1, birth_city='Editor draft synthetic city', csrf_token=csrf(form))
    assert editor.post('/person/1/suggest', base_url=ORIGIN, data=data).status_code == 400
    assert editor.post('/person/1/suggest', base_url=ORIGIN, data=data,
                       headers={'Referer':'https://foreign.invalid'}).status_code == 400
    assert editor.post('/person/1/suggest', base_url=ORIGIN, data=dict(data,tree_context=2), headers=SAME).status_code == 409
    assert editor.post('/person/1/suggest', base_url=ORIGIN, data=data, headers=SAME).status_code == 302
    with edit_app.app_context():
        item = FamilySubmission.query.one()
        assert item.status == 'pending'
        assert db.session.get(Person, 1).birth_city == 'Original city'
        item_id = item.id
    path = f'/tree/submissions/{item_id}'
    assert editor.get(path, base_url=ORIGIN).status_code == 403
    form = owner.get(path, base_url=ORIGIN)
    assert form.status_code == 200 and form.headers['Referrer-Policy'] == 'same-origin'
    version = re.search(r'name="version" value="([^"]+)"', form.text)[1]
    payload = dict(tree_context=1, csrf_token=csrf(form), version=version, action='accept')
    assert owner.post(path, base_url=ORIGIN, data=payload).status_code == 400
    assert owner.post(path, base_url=ORIGIN, headers={'Referer':'https://foreign.invalid'},data=payload).status_code == 400
    assert editor.post(path, base_url=ORIGIN, headers=SAME,
                       data=dict(payload,csrf_token=csrf(editor.get('/person/1/suggest',base_url=ORIGIN)))).status_code == 403
    assert owner.post(path, base_url=ORIGIN, headers=SAME, data=payload).status_code == 302
    assert owner.post(path, base_url=ORIGIN, headers=SAME, data=payload).status_code == 409
    with edit_app.app_context():
        assert db.session.get(Person, 1).birth_city == 'Editor draft synthetic city'
        item=FamilySubmission.query.one()
        assert item.status == 'accepted' and item.answers is None


def test_link_creation_and_revocation_keep_normal_strict_csrf(edit_app):
    owner, editor = clients(edit_app)
    form = owner.get('/tree/submissions',base_url=ORIGIN)
    data = dict(tree_context=1,csrf_token=csrf(form))
    assert owner.post('/tree/submissions/link',base_url=ORIGIN,data=data).status_code == 400
    assert editor.post('/tree/submissions/link',base_url=ORIGIN,headers=SAME,
                       data=dict(data,csrf_token=csrf(editor.get('/person/1/suggest',base_url=ORIGIN)))).status_code == 403
    path=link(owner,1)
    with edit_app.app_context(): item_id=FamilySubmission.query.one().id
    form=owner.get('/tree/submissions',base_url=ORIGIN)
    revoke=f'/tree/submissions/{item_id}/revoke'
    data=dict(tree_context=1,csrf_token=csrf(form))
    assert owner.post(revoke,base_url=ORIGIN,data=data).status_code == 400
    verify_open(edit_app)
    assert owner.post(revoke,base_url=ORIGIN,headers=SAME,data=data).status_code == 302
    visitor=edit_app.test_client()
    response=visitor.get(path,base_url=ORIGIN)
    assert response.status_code == 410 and response.headers['Referrer-Policy']=='no-referrer'
    with edit_app.app_context():
        assert FamilySubmission.query.one().status=='revoked'
        assert FamilySubmission.query.one().token_digest is None


def test_valid_token_but_invalid_answer_preserves_form_without_consuming_link(edit_app):
    owner,_=clients(edit_app)
    path=link(owner,1)
    visitor=edit_app.test_client()
    token=csrf(visitor.get(path,base_url=ORIGIN))
    data=dict(birth_city='Draft city',birth_date='31.02.1991',csrf_token=token)
    response=visitor.post(path,base_url=ORIGIN,data=data)
    assert response.status_code==400 and 'Draft city' in response.text
    assert csrf(response) and response.headers['Referrer-Policy']=='no-referrer'
    verify_open(edit_app)
    response=visitor.post(path,base_url=ORIGIN,data=dict(data,birth_date='1991',csrf_token=csrf(response)))
    assert response.status_code==303
    with edit_app.app_context():
        assert FamilySubmission.query.one().answers['birth_city']=='Draft city'
