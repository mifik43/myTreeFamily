"""Real HTTPS: create and import into a separate private tree, twice."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-extra-tree-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, GedcomImportReceipt, Person, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-extra-tree-browser-') as tmp:
        temp=Path(tmp)
        cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1',
                        '-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),
            SECRET_KEY='extra-tree-browser-only',WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,
            SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),SITE_ADMIN_IDS=set(),
            SITE_TREE_INSPECTOR_EMAIL='',UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),
            DOCUMENT_FOLDER=str(temp/'documents'),MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None))
        password='synthetic-browser-only-pass'
        with app.app_context():
            owner=User(username='extra-owner',password_hash=generate_password_hash(password),email='owner@example.invalid',
                       is_confirmed=True,surname='Служебное',name='Профиль',gender='M')
            viewer=User(username='extra-viewer',password_hash=generate_password_hash(password),email='viewer@example.invalid',
                        is_confirmed=True)
            for user in (owner,viewer):
                user.account=Account(verified_email=user.email)
            db.session.add_all([owner,viewer]);db.session.flush()
            original=Tree(name='Исходное дерево',user_id=owner.id)
            db.session.add(original);db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=original.id,role='owner'),
                                TreePermission(user_id=viewer.id,tree_id=original.id,role='viewer'),
                                Person(tree_id=original.id,surname='Старая',name='Запись',gender='F')])
            db.session.commit()
            original_id=original.id;owner_id=owner.id;viewer_id=viewer.id
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        raw=b'0 HEAD\n0 @I1@ INDI\n1 NAME Parent /Branch/\n1 SEX M\n0 @I2@ INDI\n1 NAME Child /Branch/\n1 SEX F\n0 @F1@ FAM\n1 HUSB @I1@\n1 CHIL @I2@\n0 TRLR'
        upload={'name':'synthetic.ged','mimeType':'text/plain','buffer':raw}
        created_ids=[]
        try:
            with sync_playwright() as pw:
                args={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=pw.chromium.launch(**args)

                def login(username,width):
                    ctx=browser.new_context(ignore_https_errors=True,service_workers='block',
                                            viewport={'width':width,'height':844 if width<500 else 800})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page=ctx.new_page();page.goto(base+'/login')
                    page.locator('[name=username]').fill(username);page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click()
                    expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'))
                    return ctx,page

                def switch(page,tree_id):
                    page.goto(base+'/tree')
                    page.get_by_role('combobox',name='Доступные деревья').select_option(str(tree_id))
                    page.get_by_role('button',name='Переключить').click()
                    expect(page).to_have_url(base+'/tree')

                def preview(page,tree_id):
                    page.goto(base+f'/tree/import/gedcom?tree_context={tree_id}')
                    page.locator('#gedcom_file').set_input_files(upload)
                    page.get_by_role('button',name='Проверить файл').click()
                    expect(page.get_by_role('heading',name='Предварительный просмотр')).to_be_visible()

                def confirm(page):
                    page.locator('#gedcom_file').set_input_files(upload)
                    page.locator('#confirmed').check()
                    page.get_by_role('button',name='Подтвердить импорт').click()

                for width in (390,1280):
                    ctx,page=login('extra-owner',width)
                    page.goto(base+'/tree')
                    if width==1280:
                        switch(page,original_id)
                    # Verify both entry points: profile menu on phone, tree page on desktop.
                    if width==390:
                        page.get_by_role('button',name='Меню профиля · extra-owner').click()
                        page.get_by_role('link',name='Создать отдельное дерево',exact=True).click()
                    else:
                        page.get_by_role('link',name='＋ Создать отдельное дерево').click()
                    expect(page.get_by_role('heading',name='Создать отдельное личное дерево')).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    name=f'Отдельная ветвь {width}'
                    page.get_by_role('textbox',name='Название нового дерева').fill(name)
                    page.get_by_role('checkbox',name='Подтверждаю создание нового пустого дерева',exact=False).check()
                    page.get_by_role('button',name='Создать дерево').click()
                    expect(page.get_by_role('heading',name=name,exact=True)).to_be_visible()
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    with app.app_context():
                        new=Tree.query.filter_by(user_id=owner_id,name=name).one()
                        tree_id=new.id
                        assert Person.query.filter_by(tree_id=tree_id).count()==0
                        assert TreePermission.query.filter_by(tree_id=tree_id).count()==1
                        assert TreePermission.query.filter_by(tree_id=tree_id,user_id=owner_id,role='owner').count()==1
                        assert Person.query.filter_by(tree_id=original_id).count()==1
                    expect(page.get_by_role('combobox',name='Доступные деревья')).to_have_value(str(tree_id))
                    expect(page).to_have_url(base+f'/tree?tree_context={tree_id}')
                    page.get_by_role('link',name='Импортировать GEDCOM в это дерево').click()
                    page.locator('#gedcom_file').set_input_files(upload)
                    page.get_by_role('button',name='Проверить файл').click()
                    expect(page.get_by_role('heading',name='Предварительный просмотр')).to_be_visible()
                    with app.app_context():
                        assert Person.query.filter_by(tree_id=tree_id).count()==0
                        assert GedcomImportReceipt.query.filter_by(tree_id=tree_id).count()==0
                    if width==390:
                        other=ctx.new_page()
                        switch(other,original_id)
                        confirm(page)
                        expect(page.get_by_text('Дерево изменилось',exact=False).first).to_be_visible()
                        with app.app_context():
                            assert Person.query.filter_by(tree_id=tree_id).count()==0
                            assert Person.query.filter_by(tree_id=original_id).count()==1
                        switch(other,tree_id)
                        preview(page,tree_id)
                        other.close()
                    confirm(page)
                    expect(page).to_have_url(base+'/tree')
                    expect(page.get_by_text('Branch Child',exact=True)).to_be_visible()
                    with app.app_context():
                        assert Person.query.filter_by(tree_id=tree_id).count()==2
                        assert GedcomImportReceipt.query.filter_by(tree_id=tree_id).count()==1
                        assert Person.query.filter_by(tree_id=original_id).count()==1
                    page.goto(base+f'/tree/import/gedcom?tree_context={tree_id}')
                    page.locator('#gedcom_file').set_input_files(upload)
                    page.get_by_role('button',name='Проверить файл').click()
                    expect(page.get_by_text('Этот точный файл уже был импортирован',exact=False)).to_be_visible()
                    switch(page,original_id)
                    expect(page.get_by_text('Старая Запись',exact=True)).to_be_visible()
                    assert 'Branch Child' not in page.content()
                    page.get_by_role('link',name='＋ Создать отдельное дерево').click()
                    page.get_by_role('textbox',name='Название нового дерева').fill(name.upper())
                    page.get_by_role('checkbox',name='Подтверждаю создание нового пустого дерева',exact=False).check()
                    page.get_by_role('button',name='Создать дерево').click()
                    expect(page.get_by_text('У вас уже есть дерево с таким названием',exact=False)).to_be_visible()
                    assert ctx.request.post(base+'/tree/new',form={'name':'No CSRF','confirmed':'yes'}).status==400
                    created_ids.append(tree_id)
                    ctx.close()

                ctx,page=login('extra-viewer',390)
                page.goto(base+'/tree')
                assert page.get_by_role('combobox',name='Доступные деревья').count()==0
                for tree_id in created_ids:
                    assert page.goto(base+f'/tree?tree_context={tree_id}').status==409
                    assert page.goto(base+f'/tree/import/gedcom?tree_context={tree_id}').status==403
                ctx.close()
                browser.close()

            with app.app_context():
                assert Tree.query.filter_by(user_id=owner_id).count()==3
                assert Person.query.filter_by(tree_id=original_id).count()==1
                assert GedcomImportReceipt.query.count()==2
                assert Person.query.count()==5
                for tree_id in created_ids:
                    assert TreePermission.query.filter_by(tree_id=tree_id,user_id=viewer_id).count()==0
                    child=Person.query.filter_by(tree_id=tree_id,name='Child').one()
                    parent=Person.query.filter_by(tree_id=tree_id,name='Parent').one()
                    assert child.father_id==parent.id
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: 390px/1280px HTTPS, private tree creation and switching, 2 GEDCOM imports, stale context, repeat rejection, viewer isolation, CSRF.')


if __name__=='__main__':
    main()
