/* Synchronous BGRX -> H.264 for native-size desktop and mobile viewers.
 * Link with the host's libx264. Keep this optional codec in the viewer worker.
 * The caller owns pixels through encode(), and copies the borrowed output
 * before the next encode() or close(). No frame queue or callback thread.
 */
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <x264.h>

#define EXPORT __attribute__((visibility("default")))
#define MAX_KBPS 12000u
#define MAX_UNIT (6 * 1024 * 1024 - 25)

/* Limited-range BT.709. Each coefficient has 14 fractional bits. A single
 * rounding step AFTER averaging each 2x2 block avoids a chroma bias on text
 * and gradients. The X channel never enters the matrix. Even for saturated
 * inputs, all three biased expressions are positive and fit in int32_t. */
static inline uint8_t luma(const uint8_t *p)
{
    return (uint8_t)((1016 * p[0] + 10064 * p[1] + 2991 * p[2] +
                      (16 << 14) + (1 << 13)) >> 14);
}

static void scalar_rows(const uint8_t *a, const uint8_t *b, uint8_t *ya, uint8_t *yb,
                        uint8_t *cb, uint8_t *cr, uint32_t width)
{
    for (uint32_t x = 0; x < width; x += 2, a += 8, b += 8) {
        ya[x] = luma(a);
        ya[x + 1] = luma(a + 4);
        yb[x] = luma(b);
        yb[x + 1] = luma(b + 4);
        int blue = a[0] + a[4] + b[0] + b[4];
        int green = a[1] + a[5] + b[1] + b[5];
        int red = a[2] + a[6] + b[2] + b[6];
        int bias = (128 << 16) + (1 << 15);
        cb[x / 2] = (uint8_t)((7196 * blue - 5547 * green - 1649 * red + bias) >> 16);
        cr[x / 2] = (uint8_t)((7196 * red - 6536 * green - 660 * blue + bias) >> 16);
    }
}

static void scalar_444(const uint8_t *src, uint8_t *restrict y,
                       uint8_t *restrict cb, uint8_t *restrict cr, uint32_t width)
{
    const int bias = (128 << 14) + (1 << 13);
    for (uint32_t x = 0; x < width; x++, src += 4) {
        int blue = src[0], green = src[1], red = src[2];
        y[x] = luma(src);
        cb[x] = (uint8_t)((7196 * blue - 5547 * green - 1649 * red + bias) >> 14);
        cr[x] = (uint8_t)((7196 * red - 6536 * green - 660 * blue + bias) >> 14);
    }
}

#if (defined(__i386__) || defined(__x86_64__)) && defined(__GNUC__)
#include <tmmintrin.h>
#define HAS_VECTOR_ROWS 1
#define SSSE3 __attribute__((target("ssse3")))

static inline SSSE3 __m128i dot4(__m128i lo, __m128i hi, __m128i coeff)
{
    return _mm_hadd_epi32(_mm_madd_epi16(lo, coeff), _mm_madd_epi16(hi, coeff));
}

/* Four pixels per row. Keep the two adjacent 2x2 BGRX sums for chroma.
 * Unaligned loads must be wholly within each actual row, including the
 * last pair of rows on a 1366-pixel-wide capture. */
static inline SSSE3 __m128i four_pixels(const uint8_t *a, const uint8_t *b,
                                       __m128i *ya, __m128i *yb)
{
    const __m128i zero = _mm_setzero_si128();
    const __m128i y = _mm_setr_epi16(1016, 10064, 2991, 0, 1016, 10064, 2991, 0);
    const __m128i bias = _mm_set1_epi32((16 << 14) + (1 << 13));
    __m128i top = _mm_loadu_si128((const __m128i *)a);
    __m128i bottom = _mm_loadu_si128((const __m128i *)b);
    __m128i al = _mm_unpacklo_epi8(top, zero), ah = _mm_unpackhi_epi8(top, zero);
    __m128i bl = _mm_unpacklo_epi8(bottom, zero), bh = _mm_unpackhi_epi8(bottom, zero);
    *ya = _mm_srli_epi32(_mm_add_epi32(dot4(al, ah, y), bias), 14);
    *yb = _mm_srli_epi32(_mm_add_epi32(dot4(bl, bh, y), bias), 14);
    __m128i lo = _mm_add_epi16(al, bl), hi = _mm_add_epi16(ah, bh);
    return _mm_add_epi16(_mm_unpacklo_epi64(lo, hi), _mm_unpackhi_epi64(lo, hi));
}

static SSSE3 void vector_rows(const uint8_t *a, const uint8_t *b, uint8_t *ya, uint8_t *yb,
                              uint8_t *cb, uint8_t *cr, uint32_t width)
{
    const __m128i u = _mm_setr_epi16(7196, -5547, -1649, 0, 7196, -5547, -1649, 0);
    const __m128i v = _mm_setr_epi16(-660, -6536, 7196, 0, -660, -6536, 7196, 0);
    const __m128i bias = _mm_set1_epi32((128 << 16) + (1 << 15));
    uint32_t x = 0;
    for (; x + 8 <= width; x += 8, a += 32, b += 32) {
        __m128i a0, a1, b0, b1;
        __m128i lo = four_pixels(a, b, &a0, &b0);
        __m128i hi = four_pixels(a + 16, b + 16, &a1, &b1);
        __m128i y = _mm_packus_epi16(_mm_packs_epi32(a0, a1), _mm_packs_epi32(b0, b1));
        _mm_storel_epi64((__m128i *)(ya + x), y);
        _mm_storel_epi64((__m128i *)(yb + x), _mm_srli_si128(y, 8));
        __m128i du = _mm_srli_epi32(_mm_add_epi32(dot4(lo, hi, u), bias), 16);
        __m128i dv = _mm_srli_epi32(_mm_add_epi32(dot4(lo, hi, v), bias), 16);
        __m128i uv = _mm_packus_epi16(_mm_packs_epi32(du, dv), _mm_setzero_si128());
        uint32_t words[2];
        _mm_storel_epi64((__m128i *)words, uv);
        memcpy(cb + x / 2, words, 4);
        memcpy(cr + x / 2, words + 1, 4);
    }
    if (x != width)
        scalar_rows(a, b, ya + x, yb + x, cb + x / 2, cr + x / 2, width - x);
}

static inline SSSE3 __m128i channel8(__m128i a, __m128i b, __m128i c, __m128i d,
                                    __m128i coefficients, __m128i bias)
{
    __m128i lo = _mm_srli_epi32(_mm_add_epi32(dot4(a, b, coefficients), bias), 14);
    __m128i hi = _mm_srli_epi32(_mm_add_epi32(dot4(c, d, coefficients), bias), 14);
    return _mm_packus_epi16(_mm_packs_epi32(lo, hi), _mm_setzero_si128());
}

static SSSE3 void vector_444(const uint8_t *src, uint8_t *y, uint8_t *cb, uint8_t *cr,
                            uint32_t width)
{
    const __m128i l = _mm_setr_epi16(1016, 10064, 2991, 0, 1016, 10064, 2991, 0);
    const __m128i u = _mm_setr_epi16(7196, -5547, -1649, 0, 7196, -5547, -1649, 0);
    const __m128i v = _mm_setr_epi16(-660, -6536, 7196, 0, -660, -6536, 7196, 0);
    const __m128i black = _mm_set1_epi32((16 << 14) + (1 << 13));
    const __m128i center = _mm_set1_epi32((128 << 14) + (1 << 13));
    const __m128i zero = _mm_setzero_si128();
    uint32_t x = 0;
    for (; x + 8 <= width; x += 8, src += 32) {
        __m128i p = _mm_loadu_si128((const __m128i *)src);
        __m128i q = _mm_loadu_si128((const __m128i *)(src + 16));
        __m128i a = _mm_unpacklo_epi8(p, zero), b = _mm_unpackhi_epi8(p, zero);
        __m128i c = _mm_unpacklo_epi8(q, zero), d = _mm_unpackhi_epi8(q, zero);
        _mm_storel_epi64((__m128i *)(y + x), channel8(a, b, c, d, l, black));
        _mm_storel_epi64((__m128i *)(cb + x), channel8(a, b, c, d, u, center));
        _mm_storel_epi64((__m128i *)(cr + x), channel8(a, b, c, d, v, center));
    }
    if (x != width)
        scalar_444(src, y + x, cb + x, cr + x, width - x);
}
#endif

typedef void (*convert_rows)(const uint8_t *, const uint8_t *, uint8_t *, uint8_t *,
                             uint8_t *, uint8_t *, uint32_t);

struct encoder {
    x264_t *codec;
    uint32_t stride;
    size_t length;
    int64_t pts;
    x264_picture_t scratch;
    convert_rows rows;
    void (*row444)(const uint8_t *, uint8_t *, uint8_t *, uint8_t *, uint32_t);
    uint32_t height;
    uint32_t kbps, fps, threads;
    int rgb;
};

EXPORT uint32_t chimera_x264_abi(void)
{
    return 0x00010001u;
}

static struct encoder *open_codec(uint32_t width, uint32_t height, uint32_t kbps,
                                  uint32_t fps, uint32_t threads, int mobile, int rgb)
{
    if (width < 16 || height < 16 || width > 3840 || height > 4320 ||
        width * height > 2500000 || (width | height) & 1 ||
        kbps < 800 || kbps > 24000 || fps < 5 || fps > 60 ||
        threads < 1 || threads > 4)
        return NULL;

    x264_param_t param;
    const char *preset = mobile ? "superfast" : "ultrafast";
    if (x264_param_default_preset(&param, preset, "zerolatency") < 0)
        return NULL;
    param.i_width = (int)width;
    param.i_height = (int)height;
    param.i_csp = mobile ? X264_CSP_I420 : X264_CSP_I444;
    param.i_bitdepth = 8;
    param.i_log_level = X264_LOG_ERROR;
    param.i_threads = (int)threads;
    param.b_sliced_threads = threads > 1;
    param.i_slice_count = (int)threads;
    param.i_sync_lookahead = 0;
    param.i_bframe = 0;
    param.i_keyint_max = fps > 45 ? (int)fps * 2 : 90;
    param.i_scenecut_threshold = 0;
    param.i_fps_num = fps;
    param.i_fps_den = 1;
    param.i_timebase_num = 1;
    param.i_timebase_den = fps;
    param.b_vfr_input = 0;
    param.b_annexb = 1;
    param.b_repeat_headers = 1;
    param.rc.i_lookahead = 0;
    param.rc.i_rc_method = X264_RC_CRF;
    param.rc.f_rf_constant = kbps >= 8000 ? 16.0f : kbps >= 4000 ? 18.0f : 21.0f;
    param.rc.i_vbv_max_bitrate = (int)(kbps > MAX_KBPS ? MAX_KBPS : kbps);
    param.rc.i_vbv_buffer_size = param.rc.i_vbv_max_bitrate / 3;
    param.rc.f_vbv_buffer_init = 0.75f;
    /* Preserve one chroma sample per pixel on desktop. Encoding Y' rather
     * than G lets the rate controller keep neutral text and backgrounds
     * neutral even when it has very few bits left for the color planes. */
    param.vui.b_fullrange = 0;
    param.vui.i_colmatrix = 1;
    param.vui.i_colorprim = 1;
    param.vui.i_transfer = 1;

    if (mobile) {
        /* Keep a single bounded VBV. Uniform quantization preserves the
         * flat-colour detail in text and leaves the idle PNG repair exact. */
        param.rc.f_rf_constant = kbps >= 6000 ? 19.0f : 20.0f;
        param.rc.i_aq_mode = 0;
        param.rc.f_vbv_buffer_init = 0.82f;
        param.vui.i_chroma_loc = 1; /* Centered between the four luma samples. */
    } else if (rgb) {
        /* GBR avoids the YUV round trip for low-detail, adequately funded
         * frames. Always request a full reconstruction for validation. */
        param.i_csp = X264_CSP_BGRA;
        param.vui.b_fullrange = 1;
        param.vui.i_colmatrix = 0;
        param.vui.i_transfer = 13;
        param.b_full_recon = 1;
        param.rc.f_rf_constant = 18.0f;
    }
    if (x264_param_apply_profile(&param, mobile ? "high" : "high444") < 0) {
        x264_param_cleanup(&param);
        return NULL;
    }
    struct encoder *self = calloc(1, sizeof(*self));
    if (self)
        self->codec = x264_encoder_open(&param);
    x264_param_cleanup(&param);
    if (!self || !self->codec) {
        free(self);
        return NULL;
    }
    if (x264_encoder_maximum_delayed_frames(self->codec) != 0) {
        x264_encoder_close(self->codec);
        free(self);
        return NULL;
    }
    int csp = mobile ? X264_CSP_I420 : X264_CSP_I444;
    if (!rgb && x264_picture_alloc(&self->scratch, csp, (int)width, (int)height) < 0) {
        x264_encoder_close(self->codec);
        free(self);
        return NULL;
    }
    if (mobile) {
        self->rows = scalar_rows;
#ifdef HAS_VECTOR_ROWS
        if (__builtin_cpu_supports("ssse3"))
            self->rows = vector_rows;
#endif
    } else if (!rgb) {
        self->row444 = scalar_444;
#ifdef HAS_VECTOR_ROWS
        if (__builtin_cpu_supports("ssse3"))
            self->row444 = vector_444;
#endif
    }
    self->rgb = rgb;
    self->kbps = kbps;
    self->fps = fps;
    self->threads = threads;
    self->height = height;
    self->stride = width * 4;
    self->length = (size_t)self->stride * height;
    return self;
}

EXPORT struct encoder *chimera_x264_open(uint32_t width, uint32_t height,
                                        uint32_t kbps, uint32_t fps, uint32_t threads)
{
    /* At least 1/4.8 bit per pixel at the *effective* VBV ceiling.
     * Bounds are also enforced by open_codec before opening the library. */
    uint32_t rate = kbps > MAX_KBPS ? MAX_KBPS : kbps;
    int rgb = rate >= 8000 && width <= 3840 && height <= 4320 &&
              (uint64_t)width * height * fps <= (uint64_t)rate * 4800;
    return open_codec(width, height, kbps, fps, threads, 0, rgb);
}

EXPORT struct encoder *chimera_x264_open420(uint32_t width, uint32_t height,
                                           uint32_t kbps, uint32_t fps, uint32_t threads)
{
    return open_codec(width, height, kbps, fps, threads, 1, 0);
}

static void prepare_image(struct encoder *self, const uint8_t *bgrx, x264_picture_t *input)
{
    x264_picture_init(input);
    if (self->rgb) {
        input->img.i_csp = X264_CSP_BGRA;
        input->img.i_plane = 1;
        input->img.i_stride[0] = self->stride;
        input->img.plane[0] = (uint8_t *)bgrx;
        return;
    }
    input->img = self->scratch.img;
    const int *pitch = input->img.i_stride;
    if (self->row444) {
        for (uint32_t y = 0; y < self->height; ++y)
            self->row444(bgrx + y * self->stride, input->img.plane[0] + y * pitch[0],
                         input->img.plane[1] + y * pitch[1],
                         input->img.plane[2] + y * pitch[2], self->stride / 4);
        return;
    }
    for (uint32_t y = 0; y < self->height; y += 2) {
        const uint8_t *src = bgrx + y * self->stride;
        uint8_t *top = input->img.plane[0] + y * pitch[0];
        self->rows(src, src + self->stride, top, top + pitch[0],
                   input->img.plane[1] + (y / 2) * pitch[1],
                   input->img.plane[2] + (y / 2) * pitch[2], self->stride / 4);
    }
}

/* For direct GBR, bound the absolute error of every sample, including the
 * bottom rows that VBV can starve. The unused input byte is ignored. */
#define MAX_GBR_ERROR 12

static int bounded_row(const uint8_t *src, const uint8_t *g, const uint8_t *b,
                       const uint8_t *r, uint32_t width)
{
    for (uint32_t x = 0; x < width; ++x, src += 4)
        if (abs(src[0] - b[x]) > MAX_GBR_ERROR ||
            abs(src[1] - g[x]) > MAX_GBR_ERROR ||
            abs(src[2] - r[x]) > MAX_GBR_ERROR)
            return 0;
    return 1;
}

#ifdef HAS_VECTOR_ROWS
static inline SSSE3 __m128i excess4(const uint8_t *src, __m128i actual)
{
    const __m128i limit = _mm_setr_epi8(
        MAX_GBR_ERROR, MAX_GBR_ERROR, MAX_GBR_ERROR, -1,
        MAX_GBR_ERROR, MAX_GBR_ERROR, MAX_GBR_ERROR, -1,
        MAX_GBR_ERROR, MAX_GBR_ERROR, MAX_GBR_ERROR, -1,
        MAX_GBR_ERROR, MAX_GBR_ERROR, MAX_GBR_ERROR, -1);
    __m128i expected = _mm_loadu_si128((const __m128i *)src);
    __m128i diff = _mm_or_si128(_mm_subs_epu8(actual, expected),
                                _mm_subs_epu8(expected, actual));
    return _mm_subs_epu8(diff, limit);
}

static SSSE3 int bounded_row_fast(const uint8_t *src, const uint8_t *g,
                                  const uint8_t *b, const uint8_t *r, uint32_t width)
{
    const __m128i zero = _mm_setzero_si128();
    __m128i bad = zero;
    uint32_t x = 0;
    for (; x + 16 <= width; x += 16, src += 64) {
        __m128i gb = _mm_loadu_si128((const __m128i *)(g + x));
        __m128i bb = _mm_loadu_si128((const __m128i *)(b + x));
        __m128i rb = _mm_loadu_si128((const __m128i *)(r + x));
        __m128i a = _mm_unpacklo_epi8(bb, gb), c = _mm_unpackhi_epi8(bb, gb);
        __m128i d = _mm_unpacklo_epi8(rb, zero), e = _mm_unpackhi_epi8(rb, zero);
        __m128i lo = _mm_or_si128(excess4(src, _mm_unpacklo_epi16(a, d)),
                                   excess4(src + 16, _mm_unpackhi_epi16(a, d)));
        __m128i hi = _mm_or_si128(excess4(src + 32, _mm_unpacklo_epi16(c, e)),
                                   excess4(src + 48, _mm_unpackhi_epi16(c, e)));
        bad = _mm_or_si128(bad, _mm_or_si128(lo, hi));
    }
    return _mm_movemask_epi8(_mm_cmpeq_epi8(bad, zero)) == 0xffff &&
           bounded_row(src, g + x, b + x, r + x, width - x);
}
#endif

static int faithful_rgb(const struct encoder *self, const x264_image_t *image,
                        const uint8_t *source)
{
    if (image->i_csp != X264_CSP_I444 || image->i_plane != 3)
        return 0;
    uint32_t width = self->stride / 4;
    for (int c = 0; c < 3; ++c)
        if (!image->plane[c] || image->i_stride[c] < (int)width)
            return 0;
    int (*check)(const uint8_t *, const uint8_t *, const uint8_t *,
                 const uint8_t *, uint32_t) = bounded_row;
#ifdef HAS_VECTOR_ROWS
    if (__builtin_cpu_supports("ssse3"))
        check = bounded_row_fast;
#endif
    for (uint32_t y = 0; y < self->height; y++, source += self->stride) {
        const uint8_t *g = image->plane[0] + (size_t)y * image->i_stride[0];
        const uint8_t *b = image->plane[1] + (size_t)y * image->i_stride[1];
        const uint8_t *r = image->plane[2] + (size_t)y * image->i_stride[2];
        if (!check(source, g, b, r, width))
            return 0;
    }
    return 1;
}

/* Sparse sampling only avoids wasted double encodes. It never decides
 * whether a compressed frame is fit to send. */
static int many_edges(const struct encoder *self, const uint8_t *src)
{
    uint32_t width = self->stride / 4;
    uint32_t budget = (width / 8) * (self->height / 8) / 32;
    for (uint32_t y = 0; y + 8 <= self->height; y += 8) {
        const uint8_t *p = src + y * self->stride + 1;
        for (uint32_t x = 0; x + 8 <= width; x += 8, p += 32) {
            if (abs(p[0] - p[4]) > 20 || abs(p[0] - p[self->stride]) > 20) {
                if (!budget)
                    return 1;
                --budget;
            }
        }
    }
    return 0;
}

/* Every new codec, including an in-stream change of matrix, must start
 * with independent parameter sets and a self-contained picture. */
static int starts_sequence(const x264_nal_t *nals, int count)
{
    int stage = 0;
    for (int i = 0; i < count; ++i) {
        switch (nals[i].i_type) {
        case NAL_SPS:
            if (stage != 0)
                return 0;
            stage = 1;
            break;
        case NAL_PPS:
            if (stage != 1)
                return 0;
            stage = 2;
            break;
        case NAL_SLICE_IDR:
            if (stage < 2)
                return 0;
            stage = 3;
            break;
        case NAL_SLICE:
        case NAL_SLICE_DPA:
        case NAL_SLICE_DPB:
        case NAL_SLICE_DPC:
            return 0;
        }
    }
    return stage == 3;
}

/* Zero is private to the wrapper: discard this GBR picture and encode the
 * same input as a new YUV sequence. Do not expose borrowed bytes until all
 * checks have passed. */
static int encode_picture(struct encoder *self, const uint8_t *bgrx,
                          const uint8_t **unit, int *key)
{
    x264_picture_t input, output;
    prepare_image(self, bgrx, &input);
    x264_picture_init(&output);
    input.i_pts = self->pts++;
    x264_nal_t *nals = NULL;
    int count = 0;
    int size = x264_encoder_encode(self->codec, &nals, &count, &input, &output);
    if (size <= 0 || !nals || count <= 0 || !nals[0].p_payload ||
        output.i_pts != input.i_pts)
        return -EIO;
    if (size > MAX_UNIT)
        return -EOVERFLOW;
    /* x264 guarantees the payloads for one access unit are contiguous. */
    int total = 0;
    for (int i = 0; i < count; i++) {
        if (nals[i].i_payload <= 0 || nals[i].i_payload > size - total ||
            nals[i].p_payload != nals[0].p_payload + total)
            return -EIO;
        total += nals[i].i_payload;
    }
    if (total != size)
        return -EIO;
    if (input.i_pts == 0 && (!output.b_keyframe || !starts_sequence(nals, count)))
        return -EIO;
    if (self->rgb && !faithful_rgb(self, &output.img, bgrx))
        return 0;
    *unit = nals[0].p_payload;
    *key = output.b_keyframe != 0;
    return size;
}

static int restart_444(struct encoder *self)
{
    /* Release the rejected reference chain first. Never hold two encoders
     * at once or allow a later P picture to reference the rejected frame. */
    x264_encoder_close(self->codec);
    self->codec = NULL;
    struct encoder *next = open_codec(self->stride / 4, self->height, self->kbps,
                                      self->fps, self->threads, 0, 0);
    if (!next)
        return -ENOMEM;
    *self = *next;
    free(next);
    return 0;
}

EXPORT int chimera_x264_encode(struct encoder *self, const uint8_t *bgrx, size_t length,
                              const uint8_t **unit, int *key)
{
    if (!unit || !key)
        return -EINVAL;
    *unit = NULL;
    *key = 0;
    if (!self || !bgrx || length != self->length)
        return -EINVAL;
    if (!self->codec)
        return -EIO;

    int size = 0;
    if (!self->rgb || !many_edges(self, bgrx))
        size = encode_picture(self, bgrx, unit, key);
    if (size == 0) {
        int status = restart_444(self);
        if (status < 0)
            return status;
        size = encode_picture(self, bgrx, unit, key);
    }
    if (size < 0) {
        x264_encoder_close(self->codec);
        self->codec = NULL;
    }
    return size;
}

EXPORT void chimera_x264_close(struct encoder *self)
{
    if (self) {
        if (self->codec)
            x264_encoder_close(self->codec);
        if (!self->rgb)
            x264_picture_clean(&self->scratch);
        free(self);
    }
}
