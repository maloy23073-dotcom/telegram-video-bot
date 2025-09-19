// webapp/app.js
const SIGNALING_WS = (window.SIGNALING_WS_URL || (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
const STUN_SERVERS = [{ urls: "stun:stun.l.google.com:19302" }];

let socket = null;
let localStream = null;
let pcs = {}; // peer_id -> RTCPeerConnection
let clientId = Math.random().toString(36).substring(2,9);
let roomCode = null;
let timerInterval = null;
let startTime = null;

const joinBtn = document.getElementById('joinBtn');
const codeInput = document.getElementById('code');
const status = document.getElementById('status');
const callArea = document.getElementById('callArea');
const localVideo = document.getElementById('localVideo');
const remotes = document.getElementById('remotes');
const toggleMic = document.getElementById('toggleMic');
const toggleCam = document.getElementById('toggleCam');
const leaveBtn = document.getElementById('leaveBtn');
const timerEl = document.getElementById('timer');

async function startLocalMedia() {
  localStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: true });
  localVideo.srcObject = localStream;
}

async function connectSignaling(code) {
  socket = new WebSocket(SIGNALING_WS);
  socket.addEventListener('open', () => {
    socket.send(JSON.stringify({ type: 'join', code: code, peer_id: clientId }));
  });
  socket.addEventListener('message', async (ev) => {
    const data = JSON.parse(ev.data);
    if (data.type === 'peers') {
      // create offers to existing peers
      for (const peer of data.peers) {
        await createOffer(peer, code);
      }
      startCallUI();
    } else if (data.type === 'new_peer') {
      // someone joined after us — nothing to do; they will create offer
    } else if (data.type === 'offer' && data.target === clientId) {
      await handleOffer(data);
    } else if (data.type === 'answer' && data.target === clientId) {
      await pcs[data.from].setRemoteDescription(new RTCSessionDescription(data.answer));
    } else if (data.type === 'ice' && data.target === clientId) {
      if (pcs[data.from]) {
        try { await pcs[data.from].addIceCandidate(data.candidate); } catch(e){console.warn(e);}
      }
    } else if (data.type === 'peer_left') {
      const pid = data.peer_id;
      removePeer(pid);
    } else if (data.type === 'room_closed') {
      endCall("Комната закрыта");
    }
  });
}

async function createOffer(peerId, code) {
  const pc = new RTCPeerConnection({ iceServers: STUN_SERVERS });
  pcs[peerId] = pc;
  localStream.getTracks().forEach(t => pc.addTrack(t, localStream));
  pc.ontrack = (e) => {
    addRemoteVideo(peerId, e.streams[0]);
  };
  pc.onicecandidate = (e) => {
    if (e.candidate) {
      socket.send(JSON.stringify({ type: 'ice', code, from: clientId, target: peerId, candidate: e.candidate }));
    }
  };
  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  socket.send(JSON.stringify({ type: 'offer', code, from: clientId, target: peerId, offer }));
}

async function handleOffer(data) {
  const from = data.from, code = data.code;
  const pc = new RTCPeerConnection({ iceServers: STUN_SERVERS });
  pcs[from] = pc;
  localStream.getTracks().forEach(t => pc.addTrack(t, localStream));
  pc.ontrack = (e) => addRemoteVideo(from, e.streams[0]);
  pc.onicecandidate = (e) => {
    if (e.candidate) {
      socket.send(JSON.stringify({ type: 'ice', code, from: clientId, target: from, candidate: e.candidate }));
    }
  };
  await pc.setRemoteDescription(new RTCSessionDescription(data.offer));
  const answer = await pc.createAnswer();
  await pc.setLocalDescription(answer);
  socket.send(JSON.stringify({ type: 'answer', code, from: clientId, target: from, answer }));
}

function addRemoteVideo(peerId, stream) {
  let vid = document.getElementById('remote-' + peerId);
  if (!vid) {
    vid = document.createElement('video');
    vid.id = 'remote-' + peerId;
    vid.autoplay = true;
    vid.playsInline = true;
    remotes.appendChild(vid);
  }
  vid.srcObject = stream;
}

function removePeer(peerId) {
  if (pcs[peerId]) {
    try { pcs[peerId].close(); } catch(e){}
    delete pcs[peerId];
  }
  const v = document.getElementById('remote-' + peerId);
  if (v) v.remove();
}

function startCallUI() {
  document.querySelector('.card').classList.add('hidden');
  callArea.classList.remove('hidden');
  startTime = Date.now();
  timerInterval = setInterval(()=> {
    const s = Math.floor((Date.now() - startTime)/1000);
    const hh = String(Math.floor(s/3600)).padStart(2,'0');
    const mm = String(Math.floor((s%3600)/60)).padStart(2,'0');
    const ss = String(s%60).padStart(2,'0');
    timerEl.textContent = `${hh}:${mm}:${ss}`;
  }, 1000);
}

async function join() {
  const code = codeInput.value.trim();
  if (!/^\d{6}$/.test(code)) {
    status.textContent = "Код должен быть 6 цифр";
    return;
  }
  roomCode = code;
  status.textContent = "Запрашиваю доступ к камере/микрофону...";
  try {
    await startLocalMedia();
  } catch (e) {
    status.textContent = "Ошибка доступа к медиа: " + e.message;
    return;
  }
  status.textContent = "Подключение к сигналингу...";
  await connectSignaling(code);
}

function endCall(reason) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    try { socket.send(JSON.stringify({ type: 'leave', code: roomCode, peer_id: clientId })); socket.close(); } catch(e){}
  }
  for (const pid in pcs) {
    try { pcs[pid].close(); } catch(e){}
  }
  pcs = {};
  if (localStream) {
    localStream.getTracks().forEach(t => t.stop());
    localStream = null;
  }
  if (timerInterval) clearInterval(timerInterval);
  alert(reason || "Вы покинули звонок");
  location.reload();
}

toggleMic.onclick = () => {
  if (!localStream) return;
  const t = localStream.getAudioTracks()[0];
  if (!t) return;
  t.enabled = !t.enabled;
  toggleMic.textContent = t.enabled ? "Выкл микрофон" : "Вкл микрофон";
};
toggleCam.onclick = () => {
  if (!localStream) return;
  const t = localStream.getVideoTracks()[0];
  if (!t) return;
  t.enabled = !t.enabled;
  toggleCam.textContent = t.enabled ? "Выкл камеру" : "Вкл камеру";
};
leaveBtn.onclick = () => endCall("Вы завершили звонок");

joinBtn.onclick = join;

// If Telegram WebApp provides init data, we can prefill code (optional)
try {
  if (window.Telegram?.WebApp?.initDataUnsafe?.start_param) {
    codeInput.value = window.Telegram.WebApp.initDataUnsafe.start_param;
  }
} catch(e){}
