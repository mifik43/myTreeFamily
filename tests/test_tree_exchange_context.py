"""Existing import/export links must remember the tree the page describes."""
import re
from urllib.parse import urlsplit, parse_qs

from models import Tree, TreePermission, Person, db
from test_edit_guard import edit_app

ORIGIN = 'https://family.test'
SAME = {'Referer': ORIGIN + '/tree'}
EXPORTS = ('/tree/export/gedcom', '/tree/export/excel', '/tree/export/pdf',
           '/tree/export/book', '/tree/export/backup')
IMPORT = '/tree/import/gedcom'


def client(app, uid, tree_id):
    app.config.update(WTF_CSRF_ENABLED=True, WTF_CSRF_SSL_STRICT=True,
                      SESSION_COOKIE_SECURE=True, PUBLIC_BASE_URL=ORIGIN)
    browser = app.test_client()
    with browser.session_transaction(base_url=ORIGIN) as state:
        state['_user_id'] = str(uid)
        state['active_tree_id'] = tree_id
    return browser


def get(browser, path):
    return browser.get(path, base_url=ORIGIN)


def links(html):
    return {match.replace('&amp;', '&') for match in re.findall(r'href="([^"]+)"', html)
            if urlsplit(match).path in (*EXPORTS, IMPORT)}


def switch(browser, tree_id):
    page = get(browser, '/tree')
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
    assert browser.post('/tree/switch', base_url=ORIGIN, headers=SAME,
                        data={'tree_id':tree_id}).status_code == 400
    assert browser.post('/tree/switch', base_url=ORIGIN, headers=SAME,
                        data={'tree_id':tree_id,'csrf_token':csrf}).status_code == 302


def stale_page(response):
    assert response.status_code == 409
    assert response.cache_control.no_store
    assert response.cache_control.private
    assert 'Content-Disposition' not in response.headers
    assert 'Дерево изменилось' in response.text
    assert 'Открыть текущее дерево' in response.text
    assert 'Owner secret' not in response.text
    assert 'FOREIGN-CARD-MARKER' not in response.text


def test_exchange_links_and_two_tabs(edit_app):
    with edit_app.app_context():
        db.session.add(Tree(id=3,user_id=2,name='Other owned tree'))
        db.session.flush()
        db.session.add(Person(id=4,tree_id=3,surname='FOREIGN-CARD-MARKER',name='Unrelated',
                              gender='M'))
        db.session.commit()
    owner = client(edit_app, 2, 2)
    opened = get(owner, '/tree')
    assert opened.status_code == 200 and '<h1 class="mb-1">Other family</h1>' in opened.text
    entries = links(opened.text)
    assert {urlsplit(path).path for path in entries} == set((*EXPORTS, IMPORT))
    # Reproduce the actual stale UI: retain the links, then switch another tab.
    switch(owner, 3)
    stale_gedcom = next(path for path in entries if urlsplit(path).path == EXPORTS[0])
    stale_page(get(owner, stale_gedcom))
    for path in entries:
        assert parse_qs(urlsplit(path).query) == {'tree_context':['2']}
        stale_page(get(owner, path))
    assert get(owner, '/tree').status_code == 200
    assert 'Other owned tree' in get(owner, '/tree').text
    with owner.session_transaction(base_url=ORIGIN) as state:
        assert state['active_tree_id'] == 3

    # Explicitly switching back restores the original links and correct
    # downloads. The selected tree and notes haven't been changed.
    switch(owner, 2)
    for path in entries:
        response = get(owner, path)
        assert response.status_code == 200
        if urlsplit(path).path in EXPORTS:
            assert 'Content-Disposition' in response.headers
            filename = response.headers['Content-Disposition'].split('filename=')[1]
            assert filename.startswith(('tree_2', 'family-book-2'))
            assert response.cache_control.no_store
    gedcom = get(owner, stale_gedcom)
    assert 'FOREIGN-CARD-MARKER' not in gedcom.text and 'Foreign' in gedcom.text

    profile = get(owner, '/person/3')
    assert '/tree/export/pdf?start=3&amp;tree_context=2' in profile.text
    assert '/tree/export/book?tree_context=2' in get(owner,'/').text
    retry = get(owner, IMPORT+'?tree_context=2')
    assert retry.status_code == 200
    with edit_app.app_context():
        assert db.session.get(Person, 1).extra_info == 'Owner secret'
        assert db.session.get(Person, 4).surname == 'FOREIGN-CARD-MARKER'
        assert Person.query.count() == 4


def test_exchange_preserves_live_rights_and_legacy_urls(edit_app):
    editor = client(edit_app, 2, 1)
    for path in EXPORTS[:-1] + (IMPORT,):
        assert get(editor, path+'?tree_context=1').status_code == 200
        assert get(editor, path).status_code == 200
        for context in ('2','0','bad','','1&tree_context=1','1&tree_context=2'):
            stale_page(get(editor, path+'?tree_context='+context))
    assert get(editor, EXPORTS[-1]+'?tree_context=1').status_code == 403
    assert get(editor, EXPORTS[-1]+'?tree_context=2').status_code == 403
    assert 'Owner secret' not in get(editor,EXPORTS[0]+'?tree_context=1').text

    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).one().role='viewer'
        db.session.commit()
    assert not links(get(editor,'/tree').text)
    for path in (*EXPORTS, IMPORT):
        for suffix in ('','?tree_context=1','?tree_context=2'):
            assert get(editor,path+suffix).status_code == 403
    # Revocation can automatically fall back to the editor's own tree. The
    # already-rendered export link still must not download that other tree.
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).delete()
        db.session.commit()
    stale_page(get(editor, EXPORTS[0]+'?tree_context=1'))
    with editor.session_transaction(base_url=ORIGIN) as state:
        assert state['active_tree_id'] == 2

    owner = client(edit_app,1,1)
    for path in (*EXPORTS,IMPORT):
        stale_page(get(owner,path+'?tree_context=2'))
    assert owner.head(EXPORTS[0]+'?tree_context=2',base_url=ORIGIN).status_code == 409
