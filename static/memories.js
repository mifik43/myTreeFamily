(() => {
    const file = document.querySelector('#recording');
    const start = document.querySelector('#record');
    const stop = document.querySelector('#stop');
    const status = document.querySelector('#record-status');
    const player = document.querySelector('#listen');
    const save = document.querySelector('#save-memory');
    let preview, recorder, timer;
    function listen() {
        if (preview) URL.revokeObjectURL(preview);
        player.hidden = !file.files.length;
        if (file.files.length) {
            preview = URL.createObjectURL(file.files[0]);
            player.src = preview;
        }
    }
    file.addEventListener('change', listen);
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.DataTransfer) return;
    start.hidden = false;
    status.textContent = '';
    function reset() {
        clearInterval(timer);
        recorder?.stream.getTracks().forEach(track => track.stop());
        start.disabled = file.disabled = save.disabled = false;
        stop.hidden = true;
    }
    start.onclick = async () => {
        let stream;
        player.pause();
        try {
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
                status.textContent = 'Запись готова. Прослушайте её перед сохранением.';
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
