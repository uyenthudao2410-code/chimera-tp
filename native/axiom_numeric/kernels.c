/* Fixed arithmetic kernels. Exported functions accept data arrays only.
 * Optional translation unit for the Windows and Linux x86-64 numerical sidecar.
 */
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <immintrin.h>
#ifdef _MSC_VER
#include <intrin.h>
#define API __declspec(dllexport)
#define ISA(s) __declspec(noinline)
#else
#include <cpuid.h>
#define API __attribute__((visibility("default")))
#define ISA(s) __attribute__((target(s),noinline))
#endif

/* LLVM 19+ exposes EVEX-512 as a separate subtarget for 512-bit intrinsics. */
#if defined(__clang__) && __clang_major__ >= 19
#define SIMD512 "avx512f,evex512"
#else
#define SIMD512 "avx512f"
#endif

#define P 998244353u
#define ROOT 3u
#define NEG_INV 998244351u
enum { CLMUL = 1, AVX2_OS = 2, AVX512_OS = 4, GFNI = 8 };

static void cpuid(unsigned leaf, unsigned sub, unsigned r[4]) {
#ifdef _MSC_VER
    __cpuidex((int *)r, (int)leaf, (int)sub);
#else
    __cpuid_count(leaf, sub, r[0], r[1], r[2], r[3]);
#endif
}

API unsigned ax_caps(void) {
    unsigned r[4], flags = 0;
    cpuid(0, 0, r);
    unsigned max_leaf = r[0];
    cpuid(1, 0, r);
    if (r[2] & (1u << 1)) flags |= CLMUL;
    if (!(r[2] & (1u << 27)) || !(r[2] & (1u << 28)) || max_leaf < 7) return flags;
#ifdef _MSC_VER
    unsigned xcr = (unsigned)_xgetbv(0);
#else
    unsigned xcr, hi;
    __asm__ volatile ("xgetbv" : "=a"(xcr), "=d"(hi) : "c"(0));
#endif
    if ((xcr & 6) != 6) return flags;
    cpuid(7, 0, r);
    if (r[1] & (1u << 5)) flags |= AVX2_OS;
    if ((xcr & 0xe6) == 0xe6 && (r[1] & (1u << 16)) && (r[1] & (1u << 30))) flags |= AVX512_OS;
    if (r[2] & (1u << 8)) flags |= GFNI;
    return flags;
}

/* Up to 256 projected signed-int8 products per coefficient. A single
 * int32 product fits; summing across a latent row requires int64. */
static ISA(SIMD512 ",avx512bw") void tala_dot_rows_avx512(const int8_t *bank, const int32_t *q,
                                                          int64_t *out, unsigned rows, unsigned width) {
    for (unsigned r = 0; r < rows; ++r) {
        const int8_t *v = bank + (size_t)r * width;
        __m512i acc_lo = _mm512_setzero_si512();
        __m512i acc_hi = _mm512_setzero_si512();
        unsigned i = 0;
        for (; i + 16 <= width; i += 16) {
            __m128i bytes = _mm_loadu_si128((const __m128i *)(v + i));
            __m512i lhs = _mm512_cvtepi8_epi32(bytes);
            __m512i rhs = _mm512_loadu_si512((const void *)(q + i));
            __m512i products = _mm512_mullo_epi32(lhs, rhs);
            __m256i lo8 = _mm512_castsi512_si256(products);
            __m256i hi8 = _mm512_extracti64x4_epi64(products, 1);
            acc_lo = _mm512_add_epi64(acc_lo, _mm512_cvtepi32_epi64(lo8));
            acc_hi = _mm512_add_epi64(acc_hi, _mm512_cvtepi32_epi64(hi8));
        }
        __m512i acc = _mm512_add_epi64(acc_lo, acc_hi);
        int64_t lanes[8];
        _mm512_storeu_si512((void *)lanes, acc);
        int64_t sum = lanes[0] + lanes[1] + lanes[2] + lanes[3]
                    + lanes[4] + lanes[5] + lanes[6] + lanes[7];
        for (; i < width; ++i) sum += (int64_t)v[i] * q[i];
        out[r] = sum;
    }
}

static ISA("avx2") void tala_dot_rows_avx2(const int8_t *bank, const int32_t *q,
                                           int64_t *out, unsigned rows, unsigned width) {
    for (unsigned r = 0; r < rows; ++r) {
        const int8_t *v = bank + (size_t)r * width;
        __m256i acc_lo = _mm256_setzero_si256();
        __m256i acc_hi = _mm256_setzero_si256();
        unsigned i = 0;
        for (; i + 8 <= width; i += 8) {
            __m128i bytes = _mm_loadl_epi64((const __m128i *)(v + i));
            __m256i lhs = _mm256_cvtepi8_epi32(bytes);
            __m256i rhs = _mm256_loadu_si256((const __m256i *)(q + i));
            __m256i products = _mm256_mullo_epi32(lhs, rhs);
            __m128i lo4 = _mm256_castsi256_si128(products);
            __m128i hi4 = _mm256_extracti128_si256(products, 1);
            acc_lo = _mm256_add_epi64(acc_lo, _mm256_cvtepi32_epi64(lo4));
            acc_hi = _mm256_add_epi64(acc_hi, _mm256_cvtepi32_epi64(hi4));
        }
        __m256i acc = _mm256_add_epi64(acc_lo, acc_hi);
        int64_t lanes[4];
        _mm256_storeu_si256((__m256i *)lanes, acc);
        int64_t sum = lanes[0] + lanes[1] + lanes[2] + lanes[3];
        for (; i < width; ++i) sum += (int64_t)v[i] * q[i];
        out[r] = sum;
    }
}

static void tala_dot_rows_scalar(const int8_t *bank, const int32_t *q,
                                 int64_t *out, unsigned rows, unsigned width) {
    for (unsigned r = 0; r < rows; ++r) {
        const int8_t *v = bank + (size_t)r * width;
        int64_t sum = 0;
        for (unsigned i = 0; i < width; ++i) sum += (int64_t)v[i] * q[i];
        out[r] = sum;
    }
}

static void tala_dot_dispatch(unsigned caps, const int8_t *bank, const int32_t *q,
                              int64_t *out, unsigned rows, unsigned width) {
    if (caps & AVX512_OS) tala_dot_rows_avx512(bank, q, out, rows, width);
    else if (caps & AVX2_OS) tala_dot_rows_avx2(bank, q, out, rows, width);
    else tala_dot_rows_scalar(bank, q, out, rows, width);
}

static void tala_project_one(const int8_t *decoder, const int8_t *query,
                             int32_t *proj, unsigned width, unsigned head_dim) {
    for (unsigned w = 0; w < width; ++w) {
        const int8_t *d = decoder + (size_t)w * head_dim;
        int32_t acc = 0;
        for (unsigned h = 0; h < head_dim; ++h) acc += (int32_t)d[h] * (int32_t)query[h];
        proj[w] = acc;
    }
}

API int ax_tala_dot(const int8_t *bank, const int32_t *q, int64_t *out,
                    unsigned rows, unsigned width) {
    unsigned caps = ax_caps();
    if (!(caps & (AVX512_OS | AVX2_OS)) || !rows || rows > 4096 || !width || width > 1024) return 0;
    for (unsigned i = 0; i < width; ++i)
        if (q[i] < -4194304 || q[i] > 4194304) return 0;
    tala_dot_dispatch(caps, bank, q, out, rows, width);
    return 1;
}

API int ax_tala_project(const int8_t *decoder, const int8_t *queries, int32_t *projected,
                        unsigned width, unsigned head_dim, unsigned n_queries) {
    if (!width || width > 1024 || !head_dim || head_dim > 256 || !n_queries || n_queries > 64) return 0;
    for (unsigned qi = 0; qi < n_queries; ++qi) {
        tala_project_one(decoder, queries + (size_t)qi * head_dim,
                         projected + (size_t)qi * width, width, head_dim);
    }
    return 1;
}

API int ax_tala_dot_batch(const int8_t *bank, const int32_t *q_batch, int64_t *out,
                          unsigned rows, unsigned width, unsigned n_queries) {
    unsigned caps = ax_caps();
    if (!rows || rows > 4096 || !width || width > 1024 || !n_queries || n_queries > 64) return 0;
    if ((size_t)rows * width > (1u << 19) || (size_t)rows * n_queries > 65536u) return 0;
    for (unsigned qi = 0; qi < n_queries; ++qi) {
        const int32_t *q = q_batch + (size_t)qi * width;
        for (unsigned i = 0; i < width; ++i)
            if (q[i] < -4194304 || q[i] > 4194304) return 0;
        tala_dot_dispatch(caps, bank, q, out + (size_t)qi * rows, rows, width);
    }
    return (caps & AVX512_OS) ? 2 : ((caps & AVX2_OS) ? 1 : 3);
}

API int ax_tala_scores_batch(const int8_t *bank, const int8_t *decoder, const int8_t *queries,
                             int64_t *out, unsigned rows, unsigned width,
                             unsigned head_dim, unsigned n_queries) {
    unsigned caps = ax_caps();
    if (!rows || rows > 4096 || !width || width > 1024 || !head_dim || head_dim > 256
        || !n_queries || n_queries > 64) return 0;
    if ((size_t)rows * width > (1u << 19) || (size_t)rows * n_queries > 65536u) return 0;
    int32_t proj[1024];
    for (unsigned qi = 0; qi < n_queries; ++qi) {
        tala_project_one(decoder, queries + (size_t)qi * head_dim, proj, width, head_dim);
        tala_dot_dispatch(caps, bank, proj, out + (size_t)qi * rows, rows, width);
    }
    return (caps & AVX512_OS) ? 2 : ((caps & AVX2_OS) ? 1 : 3);
}

API int ax_tala_pack_digits(const int32_t *projected, int8_t *digits,
                            unsigned n_queries, unsigned width, unsigned words) {
    if (!n_queries || n_queries > 64 || !width || width > 1024 || words != (width + 3u) / 4u) return 0;
    unsigned stride = words * 4u;
    for (unsigned qi = 0; qi < n_queries; ++qi) {
        const int32_t *src = projected + (size_t)qi * width;
        int32_t higher[1024];
        for (unsigned i = 0; i < width; ++i) {
            if (src[i] < -4194304 || src[i] > 4194304) return 0;
            higher[i] = src[i];
        }
        for (unsigned plane = 0; plane < 4; ++plane) {
            int8_t *dst = digits + ((size_t)qi * 4u + plane) * stride;
            for (unsigned i = 0; i < width; ++i) {
                int32_t v = higher[i];
                int32_t rem = (v + 64) % 128;
                if (rem < 0) rem += 128;
                int32_t d = rem - 64;
                dst[i] = (int8_t)d;
                higher[i] = (v - d) / 128;
            }
            for (unsigned i = width; i < stride; ++i) dst[i] = 0;
        }
    }
    return 1;
}

static ISA("pclmul,sse2") void clmul_batch(const uint64_t *a, const uint64_t *b, uint64_t *out, size_t n) {
    const __m128i poly = _mm_set_epi64x(0, 27);
    for (size_t i = 0; i < n; i++) {
        __m128i x = _mm_set_epi64x(0, a[i]), y = _mm_set_epi64x(0, b[i]);
        __m128i wide = _mm_clmulepi64_si128(x, y, 0);
        __m128i reduce = _mm_clmulepi64_si128(wide, poly, 1);
        __m128i carry = _mm_clmulepi64_si128(reduce, poly, 1);
        out[i] = (uint64_t)_mm_cvtsi128_si64(_mm_xor_si128(_mm_xor_si128(wide, reduce), carry));
    }
}

API int ax_gf64(const uint64_t *a, const uint64_t *b, uint64_t *out, size_t n) {
    if (!(ax_caps() & CLMUL)) return 0;
    clmul_batch(a, b, out, n);
    return 1;
}

static ISA(SIMD512 ",gfni,avx512bw") void affine64(const uint8_t *a, uint8_t *out, size_t n,
                                                  uint64_t matrix, uint8_t imm) {
    __m512i rows = _mm512_set1_epi64(matrix), bias = _mm512_set1_epi8((char)imm);
    for (size_t i = 0; i < n; i += 64) {
        size_t remaining = n-i;
        __mmask64 mask = remaining >= 64 ? UINT64_MAX : ((UINT64_C(1) << remaining)-1);
        __m512i x = _mm512_maskz_loadu_epi8(mask, a+i);
        __m512i y = _mm512_xor_si512(bias, _mm512_gf2p8affine_epi64_epi8(x, rows, 0));
        _mm512_mask_storeu_epi8(out+i, mask, y);
    }
}

API int ax_affine(const uint8_t *a, uint8_t *out, size_t n, uint64_t rows, uint8_t bias) {
    if ((ax_caps() & (GFNI|AVX512_OS)) != (GFNI|AVX512_OS)) return 0;
    affine64(a, out, n, rows, bias);
    return 1;
}

static uint32_t modpow(uint32_t a, uint32_t e) {
    uint64_t x = a, v = 1;
    for (; e; e >>= 1) {
        if (e & 1) v = v*x % P;
        x = x*x % P;
    }
    return (uint32_t)v;
}

static uint32_t mont(uint32_t a, uint32_t w) {
    uint64_t t = (uint64_t)a*w;
    uint32_t m = (uint32_t)t * NEG_INV;
    uint32_t y = (uint32_t)((t+(uint64_t)m*P) >> 32);
    return y >= P ? y-P : y;
}

static void scalar(uint32_t *a, uint32_t *b, const uint32_t *w, size_t n) {
    for (size_t i=0; i<n; i++) {
        uint32_t u=a[i], v=mont(b[i],w[i]), s=u+v, d=u+P-v;
        a[i]=s >= P ? s-P : s;
        b[i]=d >= P ? d-P : d;
    }
}

/* Montgomery reduction of the even u32 lanes, leaving the result in even lanes. */
static ISA("avx2") __m256i mont8(__m256i a, __m256i b) {
    __m256i t=_mm256_mul_epu32(a,b), p=_mm256_set1_epi32(P);
    __m256i m=_mm256_mul_epu32(t,_mm256_set1_epi32(NEG_INV));
    return _mm256_srli_epi64(_mm256_add_epi64(t,_mm256_mul_epu32(m,p)),32);
}
static ISA("avx2") void lane8(uint32_t *a, uint32_t *b, const uint32_t *w, size_t n) {
    __m256i p=_mm256_set1_epi32(P);
    for (size_t i=0; i<n; i+=8) {
        __m256i u=_mm256_loadu_si256((const __m256i*)(a+i)), v=_mm256_loadu_si256((const __m256i*)(b+i));
        __m256i z=_mm256_loadu_si256((const __m256i*)(w+i));
        __m256i even=mont8(v,z), odd=mont8(_mm256_srli_epi64(v,32),_mm256_srli_epi64(z,32));
        v=_mm256_or_si256(even,_mm256_slli_epi64(odd,32));
        v=_mm256_min_epu32(v,_mm256_sub_epi32(v,p));
        __m256i s=_mm256_add_epi32(u,v), d=_mm256_sub_epi32(_mm256_add_epi32(u,p),v);
        _mm256_storeu_si256((__m256i*)(a+i),_mm256_min_epu32(s,_mm256_sub_epi32(s,p)));
        _mm256_storeu_si256((__m256i*)(b+i),_mm256_min_epu32(d,_mm256_sub_epi32(d,p)));
    }
}
static ISA(SIMD512) __m512i mont16(__m512i a, __m512i b) {
    __m512i t=_mm512_mul_epu32(a,b), p=_mm512_set1_epi32(P);
    __m512i m=_mm512_mul_epu32(t,_mm512_set1_epi32(NEG_INV));
    return _mm512_srli_epi64(_mm512_add_epi64(t,_mm512_mul_epu32(m,p)),32);
}
static ISA(SIMD512) void lane16(uint32_t *a, uint32_t *b, const uint32_t *w, size_t n) {
    __m512i p=_mm512_set1_epi32(P);
    for (size_t i=0; i<n; i+=16) {
        __m512i u=_mm512_loadu_si512(a+i), v=_mm512_loadu_si512(b+i), z=_mm512_loadu_si512(w+i);
        __m512i even=mont16(v,z), odd=mont16(_mm512_srli_epi64(v,32),_mm512_srli_epi64(z,32));
        v=_mm512_or_si512(even,_mm512_slli_epi64(odd,32));
        v=_mm512_min_epu32(v,_mm512_sub_epi32(v,p));
        __m512i s=_mm512_add_epi32(u,v), d=_mm512_sub_epi32(_mm512_add_epi32(u,p),v);
        _mm512_storeu_si512(a+i,_mm512_min_epu32(s,_mm512_sub_epi32(s,p)));
        _mm512_storeu_si512(b+i,_mm512_min_epu32(d,_mm512_sub_epi32(d,p)));
    }
}

/* The same registered butterflies can be forced to a narrower ISA for differential tests. */
struct arithmetic_block {
    uint32_t *left, *right;
    const uint32_t *modulus;
    size_t blocks;
};
typedef void (*butterfly_plan)(struct arithmetic_block *);
static int ntt_plan(uint32_t *a, unsigned n, unsigned inverse, unsigned max_lanes,
                    butterfly_plan butterfly) {
    if (!n || n > (1u<<20) || (n & (n-1))) return 0;
    unsigned caps=ax_caps();
    uint32_t *tw=(uint32_t*)malloc((1+n/2)*sizeof(*tw));
    if (!tw) return 0;
    for (unsigned i=1,j=0; i<n; i++) {
        unsigned bit=n>>1;
        while (j & bit) { j ^= bit; bit >>= 1; }
        j ^= bit;
        if (i<j) { uint32_t tmp=a[i]; a[i]=a[j]; a[j]=tmp; }
    }
    for (unsigned h=1; h<n; h<<=1) {
        uint32_t omega=modpow(ROOT,(P-1)/(h*2));
        if (inverse) omega=modpow(omega,P-2);
        tw[0]=(UINT64_C(1)<<32)%P;
        for (unsigned j=1; j<h; j++) tw[j]=(uint64_t)tw[j-1]*omega%P;
        for (unsigned i=0; i<n; i+=2*h) {
            if (butterfly && h >= max_lanes) {
                const uint32_t prime = P;
                uint32_t *right = a + i + h;
                for (unsigned j = 0; j < h; j++) right[j] = mont(right[j], tw[j]);
                struct arithmetic_block block = {a+i, right, &prime, h/max_lanes};
                butterfly(&block);
            }
            else if (h>=16 && max_lanes>=16 && (caps&AVX512_OS)) lane16(a+i,a+i+h,tw,h);
            else if (h>=8 && max_lanes>=8 && (caps&AVX2_OS)) lane8(a+i,a+i+h,tw,h);
            else scalar(a+i,a+i+h,tw,h);
        }
    }
    if (inverse) {
        uint32_t inv=modpow(n,P-2);
        for (unsigned i=0; i<n; i++) a[i]=(uint64_t)a[i]*inv%P;
    }
    free(tw);
    return 1;
}

API int ax_ntt(uint32_t *a, unsigned n, unsigned inverse, unsigned max_lanes) {
    return ntt_plan(a, n, inverse, max_lanes, NULL);
}

API int ax_ntt_numeric(uint32_t *a, unsigned n, unsigned inverse, unsigned lanes, butterfly_plan butterfly) {
    if (!((lanes == 8 && (ax_caps() & AVX2_OS)) || (lanes == 16 && (ax_caps() & AVX512_OS)))) return 0;
    return ntt_plan(a, n, inverse, lanes, butterfly);
}

/* Metadata for a single, fixed convolution in the same field as ax_ntt. */
API int ax_convolve(const uint32_t *a, unsigned na, const uint32_t *b, unsigned nb, uint32_t *out) {
    if (!na || !nb || na > (1u<<20) || nb > (1u<<20) || na+nb-1 > (1u<<20)) return 0;
    unsigned n=1;
    while (n < na+nb-1) n <<= 1;
    uint32_t *x=(uint32_t*)calloc(n,sizeof(*x)), *y=(uint32_t*)calloc(n,sizeof(*y));
    if (!x || !y) { free(x); free(y); return 0; }
    for (unsigned i=0; i<na; i++) x[i]=a[i];
    for (unsigned i=0; i<nb; i++) y[i]=b[i];
    int ok=ax_ntt(x,n,0,16) && ax_ntt(y,n,0,16);
    if (ok) {
        for (unsigned i=0; i<n; i++) x[i]=(uint64_t)x[i]*y[i]%P;
        ok=ax_ntt(x,n,1,16);
    }
    if (ok) for (unsigned i=0; i<na+nb-1; i++) out[i]=x[i];
    free(x); free(y);
    return ok;
}

/* One modular cross-correlation supplies a necessary condition at every offset.
 * Equality is certified by comparing actual Unicode scalar values at non-wildcards.
 * Verification also makes modular collisions harmless. */
API int ax_wildcard(const uint32_t *text, unsigned n, const uint32_t *pattern, unsigned m,
                    uint32_t wildcard, uint32_t *matches) {
    if (!m || m > n || n > (1u << 20) || n + m - 1 > (1u << 20)) return -1;
    uint32_t *weights = (uint32_t*)malloc(m * sizeof(*weights));
    uint32_t *sums = (uint32_t*)malloc((n + m - 1) * sizeof(*sums));
    if (!weights || !sums) { free(weights); free(sums); return -1; }
    uint32_t target = 0, state = 0x9e3779b9u;
    for (unsigned j = 0; j < m; ++j) {
        /* Position-dependent public coefficients reduce accidental candidates. */
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        uint32_t weight = pattern[j] == wildcard ? 0 : 1 + state % (P - 1);
        weights[m - j - 1] = weight;
        target = (target + (uint64_t)weight * pattern[j]) % P;
    }
    if (!ax_convolve(text, n, weights, m, sums)) {
        free(weights); free(sums);
        return -1;
    }
    unsigned count = 0;
    for (unsigned i = 0; i <= n - m; ++i) {
        if (sums[i + m - 1] != target) continue;
        unsigned j = 0;
        while (j < m && (pattern[j] == wildcard || pattern[j] == text[i+j])) ++j;
        if (j == m) matches[count++] = i;
    }
    free(weights); free(sums);
    return (int)count;
}

