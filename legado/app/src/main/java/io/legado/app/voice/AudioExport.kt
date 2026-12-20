package io.legado.app.voice

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMuxer
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * 音频编码与导出：
 * - 段落缓存统一按 24kHz 单声道 48kbps AAC-LC 落盘，体积小且贴合人声采样率。
 * - 章节导出优先对同规格 M4A 做 MediaExtractor + MediaMuxer 无损直拼（零二次转码）；
 *   若存在旧版 44.1kHz 或 mp3/wav 缓存，自动回退重编码路径。
 */
object AudioExport {
    const val TARGET_RATE = 24000
    const val CACHE_BITRATE = 48000
    private const val TARGET_BITRATE = 48000

    private class Pcm(val sampleRate: Int, val channels: Int, val samples: ShortArray)

    /**
     * 优先无损直拼同规格 M4A（不经过二次解码/重编码），不兼容时自动回退 [encodeM4a]。
     */
    fun mergeOrEncodeM4a(
        files: List<File>,
        out: File,
        bitRate: Int = TARGET_BITRATE,
        leadMs: Int = 0,
        tailMs: Int = 0
    ) {
        if (files.isEmpty()) throw IOException("没有可导出的音频")
        if (tryMuxM4a(files, out, bitRate, leadMs, tailMs)) return
        encodeM4a(files, out, bitRate, leadMs = leadMs, tailMs = tailMs)
    }

    /** 尝试直接拷贝 AAC 帧合成为单一 M4A；任一输入格式不一致或非 AAC 返回 false 回退重编码 */
    private fun tryMuxM4a(
        files: List<File>,
        out: File,
        bitRate: Int,
        leadMs: Int,
        tailMs: Int
    ): Boolean {
        var refFormat: MediaFormat? = null
        var refRate = 0
        var refChannels = 0
        var refCsd: ByteArray? = null
        for (file in files) {
            val fmt = extractAudioFormat(file) ?: return false
            val mime = fmt.getString(MediaFormat.KEY_MIME) ?: return false
            if (mime != MediaFormat.MIMETYPE_AUDIO_AAC) return false
            val rate = fmt.getInteger(MediaFormat.KEY_SAMPLE_RATE, 0)
            val ch = fmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT, 0)
            val csd = fmt.getByteBuffer("csd-0")?.let { buf ->
                val dup = buf.duplicate()
                ByteArray(dup.remaining()).also { dup.get(it) }
            } ?: return false
            if (rate <= 0 || ch <= 0 || csd.isEmpty()) return false
            if (refFormat == null) {
                refFormat = fmt
                refRate = rate
                refChannels = ch
                refCsd = csd
            } else if (rate != refRate || ch != refChannels || !csd.contentEquals(refCsd)) {
                return false
            }
        }
        val trackFormat = refFormat ?: return false
        val silenceFrame = if (leadMs > 0 || tailMs > 0) {
            encodeSilentAacFrame(refRate, refChannels, bitRate, refCsd!!) ?: return false
        } else {
            null
        }
        val frameSamples = 1024L
        var muxer: MediaMuxer? = null
        var muxerStarted = false
        try {
            out.parentFile?.mkdirs()
            if (out.exists()) out.delete()
            muxer = MediaMuxer(out.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
            val trackIndex = muxer.addTrack(trackFormat)
            muxer.start()
            muxerStarted = true
            val info = MediaCodec.BufferInfo()
            var frameIndex = 0L
            fun writeSilence(ms: Int) {
                val frame = silenceFrame ?: return
                if (ms <= 0) return
                val count = ((refRate.toLong() * ms / 1000L) + frameSamples - 1) / frameSamples
                val buf = ByteBuffer.wrap(frame)
                for (i in 0 until count) {
                    buf.rewind()
                    info.offset = 0
                    info.size = frame.size
                    info.presentationTimeUs = frameIndex * frameSamples * 1_000_000L / refRate
                    info.flags = MediaCodec.BUFFER_FLAG_KEY_FRAME
                    muxer.writeSampleData(trackIndex, buf, info)
                    frameIndex++
                }
            }
            writeSilence(leadMs)
            var sampleBuf = ByteBuffer.allocate(65536)
            for (file in files) {
                val extractor = MediaExtractor()
                try {
                    extractor.setDataSource(file.absolutePath)
                    var audioTrack = -1
                    for (i in 0 until extractor.trackCount) {
                        val mime = extractor.getTrackFormat(i).getString(MediaFormat.KEY_MIME).orEmpty()
                        if (mime == MediaFormat.MIMETYPE_AUDIO_AAC) {
                            audioTrack = i
                            break
                        }
                    }
                    if (audioTrack < 0) return false
                    extractor.selectTrack(audioTrack)
                    while (true) {
                        sampleBuf.clear()
                        val size = extractor.readSampleData(sampleBuf, 0)
                        if (size < 0) break
                        if (size > 0) {
                            val flags = extractor.sampleFlags
                            if (flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0) {
                                info.offset = 0
                                info.size = size
                                info.presentationTimeUs = frameIndex * frameSamples * 1_000_000L / refRate
                                info.flags = flags
                                sampleBuf.position(0)
                                sampleBuf.limit(size)
                                muxer.writeSampleData(trackIndex, sampleBuf, info)
                                frameIndex++
                            }
                        }
                        extractor.advance()
                    }
                } finally {
                    runCatching { extractor.release() }
                }
            }
            writeSilence(tailMs)
            return true
        } catch (_: Exception) {
            runCatching { out.delete() }
            return false
        } finally {
            if (muxer != null) {
                if (muxerStarted) runCatching { muxer.stop() }
                runCatching { muxer.release() }
            }
        }
    }

    private fun extractAudioFormat(file: File): MediaFormat? {
        val extractor = MediaExtractor()
        return try {
            extractor.setDataSource(file.absolutePath)
            for (i in 0 until extractor.trackCount) {
                val fmt = extractor.getTrackFormat(i)
                if (fmt.getString(MediaFormat.KEY_MIME).orEmpty().startsWith("audio/")) {
                    return fmt
                }
            }
            null
        } catch (_: Exception) {
            null
        } finally {
            runCatching { extractor.release() }
        }
    }

    /** 生成一帧同规格静音 AAC 帧，并校验 csd-0 与目标流完全一致 */
    private fun encodeSilentAacFrame(
        sampleRate: Int,
        channels: Int,
        bitRate: Int,
        expectedCsd: ByteArray
    ): ByteArray? {
        val encoder = try {
            MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
        } catch (_: Exception) {
            return null
        }
        try {
            val fmt = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, sampleRate, channels).apply {
                setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
                setInteger(MediaFormat.KEY_BIT_RATE, bitRate)
                setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384)
            }
            encoder.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            encoder.start()
            val zeros = ByteArray(1024 * channels * 2)
            val info = MediaCodec.BufferInfo()
            var fed = 0
            var csdOk = false
            val deadline = System.currentTimeMillis() + 5_000
            while (System.currentTimeMillis() < deadline) {
                if (fed < 2) {
                    val inIdx = encoder.dequeueInputBuffer(10_000)
                    if (inIdx >= 0) {
                        val buf = encoder.getInputBuffer(inIdx) ?: return null
                        buf.clear()
                        buf.put(zeros)
                        val flag = if (fed == 1) MediaCodec.BUFFER_FLAG_END_OF_STREAM else 0
                        encoder.queueInputBuffer(inIdx, 0, zeros.size, fed * 1024L * 1_000_000L / sampleRate, flag)
                        fed++
                    }
                }
                val outIdx = encoder.dequeueOutputBuffer(info, 10_000)
                if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val csd = encoder.outputFormat.getByteBuffer("csd-0")?.let { b ->
                        val dup = b.duplicate()
                        ByteArray(dup.remaining()).also { dup.get(it) }
                    }
                    csdOk = csd != null && csd.contentEquals(expectedCsd)
                    if (!csdOk) return null
                } else if (outIdx >= 0) {
                    val outBuf = encoder.getOutputBuffer(outIdx)
                    val isConfig = info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0
                    val frame = if (!isConfig && info.size > 0 && outBuf != null) {
                        outBuf.position(info.offset)
                        outBuf.limit(info.offset + info.size)
                        ByteArray(info.size).also { outBuf.get(it) }
                    } else {
                        null
                    }
                    encoder.releaseOutputBuffer(outIdx, false)
                    if (frame != null && csdOk) return frame
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) break
                }
            }
            return null
        } catch (_: Exception) {
            return null
        } finally {
            runCatching { encoder.stop() }
            runCatching { encoder.release() }
        }
    }

    fun encodeM4a(
        files: List<File>,
        out: File,
        bitRate: Int = TARGET_BITRATE,
        gapMs: Int = 0,
        tailMs: Int = 0,
        leadMs: Int = 0
    ) {
        if (files.isEmpty()) throw IOException("没有可导出的音频")
        val encoderFormat = MediaFormat.createAudioFormat(
            MediaFormat.MIMETYPE_AUDIO_AAC,
            TARGET_RATE,
            1
        ).apply {
            setInteger(
                MediaFormat.KEY_AAC_PROFILE,
                MediaCodecInfo.CodecProfileLevel.AACObjectLC
            )
            setInteger(MediaFormat.KEY_BIT_RATE, bitRate)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384)
        }
        val encoder = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
        var muxer: MediaMuxer? = null
        var muxerStarted = false
        var trackIndex = -1
        var outputDone = false
        val bufferInfo = MediaCodec.BufferInfo()
        try {
            encoder.configure(encoderFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            encoder.start()
            out.parentFile?.mkdirs()
            if (out.exists()) out.delete()
            muxer = MediaMuxer(out.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)

            fun drainOutput(timeoutUs: Long) {
                while (true) {
                    val outIndex = encoder.dequeueOutputBuffer(bufferInfo, timeoutUs)
                    if (outIndex == MediaCodec.INFO_TRY_AGAIN_LATER) return
                    if (outIndex == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                        if (!muxerStarted) {
                            trackIndex = muxer!!.addTrack(encoder.outputFormat)
                            muxer!!.start()
                            muxerStarted = true
                        }
                        continue
                    }
                    if (outIndex < 0) return
                    val buf = encoder.getOutputBuffer(outIndex)
                    if (buf != null) {
                        if (bufferInfo.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
                            bufferInfo.size = 0
                        }
                        if (bufferInfo.size > 0) {
                            if (!muxerStarted) {
                                trackIndex = muxer!!.addTrack(encoder.outputFormat)
                                muxer!!.start()
                                muxerStarted = true
                            }
                            buf.position(bufferInfo.offset)
                            buf.limit(bufferInfo.offset + bufferInfo.size)
                            muxer!!.writeSampleData(trackIndex, buf, bufferInfo)
                        }
                    }
                    encoder.releaseOutputBuffer(outIndex, false)
                    if (bufferInfo.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) {
                        outputDone = true
                        return
                    }
                }
            }

            var samplesFed = 0L
            fun feedPcm(shorts: ShortArray) {
                if (shorts.isEmpty()) return
                val bytes = ByteBuffer.allocate(shorts.size * 2)
                    .order(ByteOrder.LITTLE_ENDIAN)
                    .apply { asShortBuffer().put(shorts) }
                    .array()
                var pos = 0
                val deadline = System.currentTimeMillis() + 60_000
                while (pos < bytes.size) {
                    drainOutput(0)
                    val inIndex = encoder.dequeueInputBuffer(10_000)
                    if (inIndex < 0) {
                        if (System.currentTimeMillis() > deadline) throw IOException("音频编码超时")
                        continue
                    }
                    val input = encoder.getInputBuffer(inIndex) ?: throw IOException("音频编码器不可用")
                    input.clear()
                    // PCM 16-bit 按偶数字节送入，避免拆开单个采样
                    val n = minOf(input.remaining(), bytes.size - pos) and 1.inv()
                    if (n <= 0) {
                        encoder.queueInputBuffer(inIndex, 0, 0, 0, 0)
                        if (System.currentTimeMillis() > deadline) throw IOException("音频编码超时")
                        continue
                    }
                    input.put(bytes, pos, n)
                    val ptsUs = samplesFed * 1_000_000L / TARGET_RATE
                    encoder.queueInputBuffer(inIndex, 0, n, ptsUs, 0)
                    samplesFed += n / 2
                    pos += n
                }
            }

            fun silence(ms: Int) = ShortArray((TARGET_RATE.toLong() * ms / 1000L).toInt())

            if (leadMs > 0) feedPcm(silence(leadMs))
            for ((index, file) in files.withIndex()) {
                if (index > 0 && gapMs > 0) feedPcm(silence(gapMs))
                val pcm = decodeAny(file)
                feedPcm(resampleToMono(pcm))
            }
            if (tailMs > 0) feedPcm(silence(tailMs))

            // 输入结束
            val eosDeadline = System.currentTimeMillis() + 60_000
            while (true) {
                drainOutput(0)
                val inIndex = encoder.dequeueInputBuffer(10_000)
                if (inIndex >= 0) {
                    val ptsUs = samplesFed * 1_000_000L / TARGET_RATE
                    encoder.queueInputBuffer(
                        inIndex, 0, 0, ptsUs,
                        MediaCodec.BUFFER_FLAG_END_OF_STREAM
                    )
                    break
                }
                if (System.currentTimeMillis() > eosDeadline) throw IOException("音频编码超时")
            }
            val deadline = System.currentTimeMillis() + 60_000
            while (!outputDone) {
                drainOutput(10_000)
                if (System.currentTimeMillis() > deadline) throw IOException("音频编码超时")
            }
        } finally {
            runCatching { encoder.stop() }
            runCatching { encoder.release() }
            if (muxer != null) {
                if (muxerStarted) runCatching { muxer!!.stop() }
                runCatching { muxer!!.release() }
            }
        }
        if (!out.isFile || out.length() <= 0) throw IOException("导出音频生成失败")
    }

    private fun decodeAny(file: File): Pcm {
        val head = ByteArray(12)
        file.inputStream().use { it.read(head) }
        val isWav = String(head, 0, 4, Charsets.US_ASCII) == "RIFF"
        return if (isWav) readWav(file) else decodeMedia(file)
    }

    private fun readWav(file: File): Pcm {
        RandomAccessFile(file, "r").use { raf ->
            val len = raf.length()
            if (len < 12) throw IOException("WAV 文件损坏")
            val head = ByteArray(12)
            raf.readFully(head)
            if (String(head, 0, 4, Charsets.US_ASCII) != "RIFF" ||
                String(head, 8, 4, Charsets.US_ASCII) != "WAVE"
            ) {
                throw IOException("WAV 文件损坏")
            }
            var audioFormat = 1
            var channels = 1
            var sampleRate = 44100
            var bits = 16
            var dataStart = -1L
            var dataLen = -1L
            var pos = 12L
            val chunkHead = ByteArray(8)
            while (pos + 8 <= len) {
                raf.seek(pos)
                raf.readFully(chunkHead)
                val id = String(chunkHead, 0, 4, Charsets.US_ASCII)
                val size = ByteBuffer.wrap(chunkHead, 4, 4)
                    .order(ByteOrder.LITTLE_ENDIAN).int.toLong()
                if (size < 0 || pos + 8 + size > len) break
                if (id == "fmt ") {
                    val b = ByteArray(minOf(size, 16L).toInt())
                    raf.readFully(b)
                    if (b.size >= 16) {
                        val bb = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN)
                        audioFormat = bb.short.toInt() and 0xFFFF
                        channels = (bb.short.toInt() and 0xFFFF).coerceAtLeast(1)
                        sampleRate = bb.int
                        bb.int
                        bb.short
                        bits = bb.short.toInt() and 0xFFFF
                    }
                } else if (id == "data") {
                    dataStart = pos + 8
                    dataLen = size
                }
                pos += 8 + size + (size and 1)
            }
            if (dataStart < 0 || dataLen <= 0) throw IOException("WAV 缺少音频数据")
            val byteLen = dataLen.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
            val raw = ByteArray(byteLen)
            raf.seek(dataStart)
            raf.readFully(raw)
            val samples: ShortArray = when {
                audioFormat == 1 && bits == 16 -> {
                    val n = raw.size / 2
                    ShortArray(n).also { arr ->
                        ByteBuffer.wrap(raw, 0, n * 2)
                            .order(ByteOrder.LITTLE_ENDIAN)
                            .asShortBuffer()
                            .get(arr)
                    }
                }

                audioFormat == 1 && bits == 24 -> {
                    val n = raw.size / 3
                    ShortArray(n) { i ->
                        val b0 = raw[i * 3].toInt() and 0xFF
                        val b1 = raw[i * 3 + 1].toInt() and 0xFF
                        val b2 = raw[i * 3 + 2].toInt()
                        val v = b0 or (b1 shl 8) or (b2 shl 16)
                        (v shr 8).toShort()
                    }
                }

                audioFormat == 1 && bits == 32 -> {
                    val n = raw.size / 4
                    val bb = ByteBuffer.wrap(raw, 0, n * 4).order(ByteOrder.LITTLE_ENDIAN)
                    ShortArray(n) { i -> (bb.int shr 16).toShort() }
                }

                audioFormat == 1 && bits == 8 -> {
                    ShortArray(raw.size) { i ->
                        (((raw[i].toInt() and 0xFF) - 128) shl 8).toShort()
                    }
                }

                audioFormat == 3 && bits == 32 -> {
                    val n = raw.size / 4
                    val bb = ByteBuffer.wrap(raw, 0, n * 4).order(ByteOrder.LITTLE_ENDIAN)
                    ShortArray(n) { i ->
                        val f = bb.float.coerceIn(-1f, 1f)
                        (f * 32767f).toInt().toShort()
                    }
                }

                else -> throw IOException("不支持的 WAV 格式")
            }
            return Pcm(sampleRate.coerceAtLeast(1), channels, samples)
        }
    }

    private fun decodeMedia(file: File): Pcm {
        val extractor = MediaExtractor()
        var decoder: MediaCodec? = null
        try {
            extractor.setDataSource(file.absolutePath)
            var trackIndex = -1
            var trackFormat: MediaFormat? = null
            for (i in 0 until extractor.trackCount) {
                val format = extractor.getTrackFormat(i)
                val mime = format.getString(MediaFormat.KEY_MIME).orEmpty()
                if (mime.startsWith("audio/")) {
                    trackIndex = i
                    trackFormat = format
                    break
                }
            }
            if (trackIndex < 0 || trackFormat == null) {
                throw IOException("无法解析音频：${file.name}")
            }
            extractor.selectTrack(trackIndex)
            val mime = trackFormat.getString(MediaFormat.KEY_MIME)!!
            var sampleRate = trackFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE, 44100)
            var channels = trackFormat.getInteger(MediaFormat.KEY_CHANNEL_COUNT, 1)
            var pcmEncoding = AudioFormat.ENCODING_PCM_16BIT
            decoder = MediaCodec.createDecoderByType(mime)
            decoder.configure(trackFormat, null, null, 0)
            decoder.start()
            val info = MediaCodec.BufferInfo()
            val baos = ByteArrayOutputStream()
            var inputDone = false
            var outputDone = false
            val decodeDeadline = System.currentTimeMillis() + 120_000
            while (!outputDone) {
                if (System.currentTimeMillis() > decodeDeadline) {
                    throw IOException("音频解码超时：${file.name}")
                }
                if (!inputDone) {
                    val inIndex = decoder.dequeueInputBuffer(10_000)
                    if (inIndex >= 0) {
                        val input = decoder.getInputBuffer(inIndex)
                            ?: throw IOException("音频解码器不可用")

                        val size = extractor.readSampleData(input, 0)
                        if (size < 0) {
                            decoder.queueInputBuffer(
                                inIndex, 0, 0, 0,
                                MediaCodec.BUFFER_FLAG_END_OF_STREAM
                            )
                            inputDone = true
                        } else {
                            val timeUs = extractor.sampleTime
                            decoder.queueInputBuffer(
                                inIndex, 0, size,
                                if (timeUs >= 0) timeUs else 0, 0
                            )
                            extractor.advance()
                        }
                    }
                }
                val outIndex = decoder.dequeueOutputBuffer(info, 10_000)
                if (outIndex == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val of = decoder.outputFormat
                    sampleRate = of.getInteger(MediaFormat.KEY_SAMPLE_RATE, sampleRate)
                    channels = of.getInteger(MediaFormat.KEY_CHANNEL_COUNT, channels)
                    if (of.containsKey(MediaFormat.KEY_PCM_ENCODING)) {
                        pcmEncoding = of.getInteger(MediaFormat.KEY_PCM_ENCODING, pcmEncoding)
                    }
                } else if (outIndex >= 0) {
                    val output = decoder.getOutputBuffer(outIndex)
                    if (output != null && info.size > 0) {
                        val bytes = ByteArray(info.size)
                        output.position(info.offset)
                        output.limit(info.offset + info.size)
                        output.get(bytes)
                        baos.write(bytes)
                    }
                    decoder.releaseOutputBuffer(outIndex, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) {
                        outputDone = true
                    }
                }
            }
            val bytes = baos.toByteArray()
            val samples = if (pcmEncoding == AudioFormat.ENCODING_PCM_FLOAT) {
                val n = bytes.size / 4
                val bb = ByteBuffer.wrap(bytes, 0, n * 4).order(ByteOrder.LITTLE_ENDIAN)
                ShortArray(n) {
                    (bb.float.coerceIn(-1f, 1f) * 32767f).toInt().toShort()
                }
            } else {
                val n = bytes.size / 2
                ShortArray(n).also { arr ->
                    ByteBuffer.wrap(bytes, 0, n * 2)
                        .order(ByteOrder.LITTLE_ENDIAN)
                        .asShortBuffer()
                        .get(arr)
                }
            }
            return Pcm(sampleRate.coerceAtLeast(1), channels.coerceAtLeast(1), samples)
        } finally {
            if (decoder != null) {
                runCatching { decoder.stop() }
                runCatching { decoder.release() }
            }
            runCatching { extractor.release() }
        }
    }

    private fun resampleToMono(data: Pcm): ShortArray {
        val ch = data.channels.coerceAtLeast(1)
        val frames = data.samples.size / ch
        if (frames <= 0) return ShortArray(0)
        val outFrames = (frames.toLong() * TARGET_RATE / data.sampleRate)
            .toInt().coerceAtLeast(1)
        val out = ShortArray(outFrames)
        val ratio = data.sampleRate.toDouble() / TARGET_RATE
        for (i in 0 until outFrames) {
            val srcPos = i * ratio
            val i0 = srcPos.toInt().coerceAtMost(frames - 1)
            val i1 = (i0 + 1).coerceAtMost(frames - 1)
            val frac = srcPos - i0
            val s0 = monoAt(data.samples, i0, ch)
            val s1 = monoAt(data.samples, i1, ch)
            out[i] = (s0 + (s1 - s0) * frac).toInt()
                .coerceIn(-32768, 32767).toShort()
        }
        return out
    }

    private fun monoAt(samples: ShortArray, frame: Int, ch: Int): Double {
        if (ch == 1) return samples[frame].toDouble()
        val base = frame * ch
        if (ch == 2) {
            return (samples[base].toDouble() + samples[base + 1].toDouble()) / 2.0
        }
        var sum = 0.0
        for (c in 0 until ch) sum += samples[base + c]
        return sum / ch
    }
}
