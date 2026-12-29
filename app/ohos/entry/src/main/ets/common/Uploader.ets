import { http } from '@kit.NetworkKit';
import { fileIo } from '@kit.CoreFileKit';
import { AppConfig } from './Config';
import { AppLog } from './AppLog';

// 分片大小：256KB（对齐 Android 端 UploadQueue.kt）
const CHUNK_BYTES: number = 256 * 1024;
// 单请求超时（分片）
const UPLOAD_TIMEOUT: number = 90000;
// 🔴 2026-12-06 取消「>40MB 转等 USB 取」：安卓端从来没有这个阈值（UploadQueue.kt 只按
//    256KB 分片 + 断点续传），40MB 在鸿蒙上等于「录 20 分钟就不自动传了」，
//    与「双端全功能对等」相违。分片本来就是为长录音设计的，没必要设上限。

export interface ChunkStatus {
  status: string;       // done / partial / empty
  received: number;
  total: number;
  next_index: number;
  recording_id?: string;
}

export interface UploadResult {
  ok: boolean;
  recordingId: string;
  chars: number;
  note: string;
  waitPc: boolean; // 太大，等 USB 取
}

/**
 * 组装 multipart/form-data 请求体。
 *
 * 🔴 2026-12-06 修：上一版只把 Content-Type 写成 multipart/form-data，body 却直接塞裸字节，
 *    没有 boundary 也没有 part 头 —— 后端 FastAPI 的 UploadFile 解析不出来，**每片都回 HTTP 400**
 *    （hdc 日志实测 18:43 三次 POST 262144 字节全 400）。安卓端一直用 OkHttp 的 MultipartBody，
 *    所以只有鸿蒙传不上去。
 */
function buildMultipart(boundary: string, filename: string, bytes: Uint8Array): ArrayBuffer {
  const head = `--${boundary}\r\n` +
    `Content-Disposition: form-data; name="file"; filename="${filename}"\r\n` +
    `Content-Type: application/octet-stream\r\n\r\n`;
  const tail = `\r\n--${boundary}--\r\n`;
  const headBytes = asciiBytes(head);
  const tailBytes = asciiBytes(tail);
  const body = new Uint8Array(headBytes.length + bytes.length + tailBytes.length);
  body.set(headBytes, 0);
  body.set(bytes, headBytes.length);
  body.set(tailBytes, headBytes.length + bytes.length);
  return body.buffer;
}

/** 仅 ASCII 的头/尾转字节（文件名是 "<draftId>.wav"，不含多字节字符） */
function asciiBytes(s: string): Uint8Array {
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) {
    out[i] = s.charCodeAt(i) & 0xff;
  }
  return out;
}

function authHeader(): Record<string, string> {
  return {
    'Content-Type': 'application/json',
    'X-Memoir-Token': AppConfig.getToken(),
  };
}

/** 查断点：已拼好直接复用 recording_id，否则从 next_index 续传 */
export async function chunkStatus(uploadId: string, total: number): Promise<ChunkStatus> {
  const url = `${AppConfig.getBaseUrl()}/api/ai/memoir/app/upload/chunk/status?upload_id=${encodeURIComponent(uploadId)}&total=${total}`;
  const req = http.createHttp();
  try {
    const resp = await req.request(url, {
      method: http.RequestMethod.GET,
      header: authHeader(),
      expectDataType: http.HttpDataType.STRING,
      connectTimeout: 15000,
      readTimeout: 30000,
    });
    const raw = typeof resp.result === 'string' ? resp.result : '{}';
    const obj = JSON.parse(raw) as ChunkStatus;
    return obj;
  } finally {
    req.destroy();
  }
}

/** 上传单片（multipart）：file 字段 + query 参数 */
async function putChunk(
  uploadId: string,
  index: number,
  total: number,
  bytes: Uint8Array,
  recordedAt: string,
  durationMs: number,
  filename: string,
): Promise<boolean> {
  const q = `upload_id=${encodeURIComponent(uploadId)}&index=${index}&total=${total}` +
    `&recorded_at=${encodeURIComponent(recordedAt)}&duration=${Math.round(durationMs / 1000)}` +
    `&filename=${encodeURIComponent(filename)}`;
  const url = `${AppConfig.getBaseUrl()}/api/ai/memoir/app/upload/chunk?${q}`;
  const boundary = `----MemoirBoundary${Date.now().toString(16)}${index}`;
  const body = buildMultipart(boundary, `${filename}.part${index}`, bytes);
  const req = http.createHttp();
  try {
    const resp = await req.request(url, {
      method: http.RequestMethod.POST,
      header: {
        'Content-Type': `multipart/form-data; boundary=${boundary}`,
        'X-Memoir-Token': AppConfig.getToken(),
      },
      extraData: body,
      expectDataType: http.HttpDataType.STRING,
      connectTimeout: 20000,
      readTimeout: UPLOAD_TIMEOUT,
    });
    const ok = resp.responseCode >= 200 && resp.responseCode < 300;
    if (!ok) {
      const text = typeof resp.result === 'string' ? resp.result : '';
      AppLog.error('upload', `分片 ${index} HTTP ${resp.responseCode} ${text.substring(0, 120)}`);
    }
    return ok;
  } finally {
    req.destroy();
  }
}

/**
 * 上传一段录音（草稿 WAV）。
 * 🔴 upload_id 用草稿 id（与 Android 一致），后端靠它做幂等去重。
 * 🔴 每片从文件 seek 读，常驻内存只有一片；重试前先查断点，不从头来。
 */
export async function uploadDraft(
  draftId: string,
  filePath: string,
  recordedAt: string,
  durationMs: number,
): Promise<UploadResult> {
  const stat = fileIo.statSync(filePath);
  const size = stat.size;
  AppLog.info('upload', `开始上传 ${draftId} ${(size / 1024 / 1024).toFixed(2)}MB`);

  // 字节数对齐 chunk 逻辑：按 256KB 向上取整
  const total = Math.max(1, Math.ceil(size / CHUNK_BYTES));
  let startIndex = 0;

  try {
    const st = await chunkStatus(draftId, total);
    if (st.status === 'done' && st.recording_id) {
      AppLog.info('upload', `${draftId} 后端已拼好，跳过`);
      return { ok: true, recordingId: st.recording_id, chars: 0, note: '已传过', waitPc: false };
    }
    if (st.status === 'partial') {
      startIndex = st.next_index;
      AppLog.info('upload', `${draftId} 续传，从第 ${startIndex + 1}/${total} 片开始`);
    }
  } catch (err) {
    startIndex = 0; // 查不到就从头传，后端按 index 覆盖，幂等
    AppLog.error('upload', `${draftId} 查断点失败，从头传`);
  }

  const file = fileIo.openSync(filePath, fileIo.OpenMode.READ_ONLY);
  try {
    for (let i = startIndex; i < total; i++) {
      const offset = i * CHUNK_BYTES;
      const len = Math.min(CHUNK_BYTES, size - offset);
      const buf = new Uint8Array(len);
      fileIo.readSync(file.fd, buf.buffer, { offset: offset, length: len });

      let sent = false;
      for (let attempt = 0; attempt < 3 && !sent; attempt++) {
        try {
          sent = await putChunk(draftId, i, total, buf, recordedAt, durationMs, `${draftId}.wav`);
        } catch (err) {
          if (attempt < 2) {
            await new Promise<void>((resolve) => setTimeout(resolve, 800 * (attempt + 1)));
          }
        }
      }
      if (!sent) {
        AppLog.error('upload', `${draftId} 第 ${i + 1}/${total} 片三次都失败`);
        return {
          ok: false, recordingId: '', chars: 0, waitPc: false,
          note: `第 ${i + 1}/${total} 片上传失败，稍后可重试`,
        };
      }
    }
  } finally {
    fileIo.closeSync(file);
  }

  // 最后一片到齐，后端自动拼接建记录；再查一次拿 recording_id
  try {
    const st = await chunkStatus(draftId, total);
    AppLog.info('upload', `${draftId} 传完 ${total} 片，recording=${st.recording_id ?? '待定'}`);
    return {
      ok: true,
      recordingId: st.recording_id ?? '',
      chars: 0,
      note: '上传完成，正在转写',
      waitPc: false,
    };
  } catch (err) {
    AppLog.info('upload', `${draftId} 传完 ${total} 片，回查状态失败`);
    return { ok: true, recordingId: '', chars: 0, note: '上传完成，正在转写', waitPc: false };
  }
}

// ── 边录边传：按停顿切段（2026-12-06）────────────────────────────────

interface SegResp {
  status?: string;
  recording_id?: string;
  note?: string;
}

export interface SegmentAck {
  ok: boolean;
  recordingId: string;
  note: string;
}

/**
 * 传一段录音 —— 这时录音**还在进行**（按口述的自然停顿切出来的）。
 *
 * 和分片上传的区别：
 *   分片 = 一整段录完的录音机械切 256KB，全齐才拼 → 20 分钟 150 片，断一片永远传不完；
 *   分段 = 按停顿切，每段几百 KB~4MB，一次 POST 就完，断了只补那一段。
 *
 * 🔴 鸿蒙没有离线 PCM→AAC 编码（@ohos.multimedia.media 只给 AVRecorder 一个 audioEncoder
 *    字段，没有 createAvCodecByMime），所以这里送的是**裸 PCM**（16k/单声道/16bit，不含
 *    WAV 头），filename 用 `.pcm` 结尾；服务端拼完补 44 字节 WAV 头再按 .wav 落盘
 *    （segment_upload.wav_header），转写链路零改动。安卓那边仍是 AAC(ADTS)。
 *
 * isFinal=true → 服务端把这个 upload_id 下的所有段按序号拼成整段、落库、入队转写，
 * 返回 recording_id。和整段上传共用同一本 done 台账，所以「传完了」只认一次。
 */
export async function uploadSegment(
  uploadId: string,
  index: number,
  isFinal: boolean,
  bytes: Uint8Array,
  recordedAt: string,
  durationSec: number,
): Promise<SegmentAck> {
  const q = `upload_id=${encodeURIComponent(uploadId)}&index=${index}` +
    `&final=${isFinal ? 1 : 0}` +
    `&recorded_at=${encodeURIComponent(recordedAt)}&duration=${durationSec}` +
    `&filename=${encodeURIComponent('s.pcm')}`;
  const url = `${AppConfig.getBaseUrl()}/api/ai/memoir/app/upload/segment?${q}`;
  const boundary = `----MemoirSeg${Date.now().toString(16)}${index}`;
  const body = buildMultipart(boundary, `s${index}.pcm`, bytes);
  const req = http.createHttp();
  try {
    const resp = await req.request(url, {
      method: http.RequestMethod.POST,
      header: {
        'Content-Type': `multipart/form-data; boundary=${boundary}`,
        'X-Memoir-Token': AppConfig.getToken(),
      },
      extraData: body,
      expectDataType: http.HttpDataType.STRING,
      connectTimeout: 20000,
      readTimeout: UPLOAD_TIMEOUT,
    });
    const text = typeof resp.result === 'string' ? resp.result : '';
    if (resp.responseCode < 200 || resp.responseCode >= 300) {
      AppLog.error('upload', `段 ${index} HTTP ${resp.responseCode} ${text.substring(0, 160)}`);
      return { ok: false, recordingId: '', note: `HTTP ${resp.responseCode}` };
    }
    const o = JSON.parse(text) as SegResp;
    const rid = o.recording_id ?? '';
    // 🔴 和整段上传同一条铁律：final 说 done 却没给记录号 = 假成功，不能当传完了
    if (isFinal && rid.length === 0) {
      AppLog.error('upload', `段 ${index} final 回执没记录号：${text.substring(0, 160)}`);
      return { ok: false, recordingId: '', note: '服务器没给记录号' };
    }
    AppLog.info('upload', `段 ${index + 1} 已收 ${bytes.length}B final=${isFinal} status=${o.status ?? ''}`);
    return { ok: true, recordingId: rid, note: o.note ?? '' };
  } finally {
    req.destroy();
  }
}
