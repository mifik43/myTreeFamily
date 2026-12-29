(() => {
    const form = document.querySelector('#memory-form');
    const file = document.querySelector('#recording');
    const start = document.querySelector('#record');
    const stop = document.querySelector('#stop');
    const status = document.querySelector('#record-status');
    const player = document.querySelector('#listen');
    const save = document.querySelector('#save-memory');
    const download = document.querySelector('#download-local');
    const checkList = document.querySelector('#check-memory-list');
    const retry = document.querySelector('#retry-memory');
    const limit = Number(form.dataset.audioLimit);
    let preview, recorder, timer, submitting = false, retryBlocked = false, recordingBusy = false;

    function oversized() {
        return file.files.length && limit > 0 && file.files[0].size > limit;
    }
    function listen() {
        if (preview) URL.revokeObjectURL(preview);
        player.hidden = download.hidden = !file.files.length;
        if (file.files.length) {
            preview = URL.createObjectURL(file.files[0]);
            player.src = download.href = preview;
            download.download = file.files[0].name || 'memory';
        } else {
            player.removeAttribute('src');
            download.removeAttribute('href');
        }
        if (!retryBlocked) {
            if (oversized()) status.textContent = 'Слишком большой файл. Можно скачать локальную копию и выбрать файл меньшего размера.';
            else if (file.files.length) status.textContent = 'Файл выбран. Можно прослушать или скачать локальную копию.';
        }
    }
    file.addEventListener('change', listen);

    function uncertain(submittedPerson) {
        retryBlocked = true;
        checkList.hidden = retry.hidden = false;
        const list = new URL(form.action);
        list.searchParams.set('person', submittedPerson);
        checkList.href = list.href;
        status.textContent = 'Сохранение не подтверждено. Запись осталась в форме. Перед повтором проверьте список в нужном дереве или скачайте локальную копию.';
    }
    retry.onclick = () => {
        retryBlocked = false;
        checkList.hidden = retry.hidden = true;
        save.disabled = submitting || recordingBusy;
        status.textContent = 'Повтор разрешён. Запись не отправлена автоматически.';
    };
    form.addEventListener('submit', async event => {
        if (submitting || retryBlocked || recordingBusy || oversized()) {
            event.preventDefault();
            if (oversized() && !retryBlocked) status.textContent = 'Слишком большой файл. Можно скачать локальную копию и выбрать файл меньшего размера.';
            return;
        }
        if (!window.fetch || !window.FormData) return;
        event.preventDefault();
        const body = new FormData(form);
        const submittedPerson = String(body.get('person') || '');
        const editable = [...form.querySelectorAll('input:not([type=hidden]), select, textarea')];
        const disabledBefore = editable.map(control => control.disabled);
        submitting = true;
        editable.forEach(control => control.disabled = true);
        start.disabled = save.disabled = true;
        status.textContent = 'Сохраняем воспоминание…';
        let completed = false;
        try {
            const response = await fetch(form.action, {
                method: 'POST', body, redirect: 'error', headers: {'Accept': 'application/json'}
            });
            const result = response.headers.get('Content-Type')?.includes('application/json') ? await response.json() : null;
            if (response.status === 201 && result?.saved === true && typeof result.location === 'string') {
                const target = new URL(result.location, window.location.origin);
                if (target.origin !== window.location.origin || target.pathname !== new URL(form.action).pathname) throw new Error('Invalid destination');
                window.location.assign(target.href);
                completed = true;
            } else if (result?.saved === false && typeof result.error === 'string') {
                status.textContent = result.error + ' Запись и черновик остались в форме.';
            } else if (response.status === 413) {
                status.textContent = 'Слишком большой файл. Запись осталась в форме; скачайте её или выберите меньший файл.';
            } else if ([400, 403, 409].includes(response.status)) {
                status.textContent = 'Запрос отклонён. Запись осталась в форме. Можно скачать её локальную копию; проверьте доступ и текущее дерево.';
            } else {
                uncertain(submittedPerson);
            }
        } catch {
            uncertain(submittedPerson);
        } finally {
            if (!completed) {
                submitting = false;
                editable.forEach((control, index) => control.disabled = disabledBefore[index]);
                start.disabled = false;
                save.disabled = retryBlocked;
            }
        }
    });

    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.DataTransfer) return;
    start.hidden = false;
    status.textContent = '';
    function reset() {
        clearInterval(timer);
        recordingBusy = false;
        recorder?.stream.getTracks().forEach(track => track.stop());
        start.disabled = file.disabled = submitting;
        save.disabled = submitting || retryBlocked;
        stop.hidden = true;
    }
    start.onclick = async () => {
        let stream;
        player.pause();
        try {
            recordingBusy = true;
            save.disabled = start.disabled = file.disabled = true;
            stream = await navigator.mediaDevices.getUserMedia({audio: true});
            const parts = [];
            recorder = new MediaRecorder(stream);
            recorder.ondataavailable = event => {
                if (event.data.size) parts.push(event.data);
            };
            recorder.onstop = () => {
                reset();
                if (!parts.length) {
                    status.textContent = 'Нет записи. Проверьте микрофон.';
                    return;
                }
                const type = recorder.mimeType;
                const ext = type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm';
                const transfer = new DataTransfer();
                transfer.items.add(new File(parts, 'memory.' + ext, {type}));
                file.files = transfer.files;
                listen();
                if (!oversized() && !retryBlocked) status.textContent = 'Запись готова. Прослушайте её или скачайте локальную копию перед сохранением.';
            };
            recorder.start(1000);
            stop.hidden = false;
            const started = Date.now();
            function tick() {
                const seconds = Math.floor((Date.now() - started) / 1000);
                status.textContent = 'Идёт запись · ' + Math.floor(seconds/60) + ':' + String(seconds % 60).padStart(2, '0');
                if (seconds >= 1800 && recorder.state === 'recording') recorder.stop();
            }
            tick();
            timer = setInterval(tick, 1000);
        } catch {
            stream?.getTracks().forEach(track => track.stop());
            reset();
            status.textContent = 'Не удалось включить микрофон. Проверьте разрешение или выберите файл.';
        }
    };
    stop.onclick = () => {
        if (recorder.state === 'recording') recorder.stop();
    };
    window.addEventListener('pagehide', reset);
})();
