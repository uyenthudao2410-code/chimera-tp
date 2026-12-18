#pragma once

#include <stdint.h>

#ifdef _WIN32
#  ifdef CHIMERA_NVENC_EXPORTS
#    define CHIMERA_NVENC_API __declspec(dllexport)
#  else
#    define CHIMERA_NVENC_API __declspec(dllimport)
#  endif
#else
#  define CHIMERA_NVENC_API
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ChimeraNvencConfig {
    int32_t monitor_idx;   // 0-based DXGI output index (Monitor 1 -> 0)
    int32_t fps;           // 15..144
    int32_t bitrate_kbps;  // 2400..28000
    int32_t codec;         // 0 = H.264 High, 1 = HEVC Main, 2 = H.264 High 4:4:4
    int32_t draw_cursor;   // 0 = hide cursor, 1 = draw cursor
    int32_t reserved;
} ChimeraNvencConfig;

typedef struct ChimeraNvencFrameInfo {
    uint32_t bytes_written; // Encoded Annex-B frame bytes written to out_buf
    uint32_t flags;         // bit0=keyframe, bit1=has_dirty_rect, bit2=idle_repeat, bit3=rpi_active, bit4=yuv444_active
    uint64_t timestamp;     // Monotonic frame timestamp (used by RPI)
    int32_t  mon_left;
    int32_t  mon_top;
    int32_t  mon_w;
    int32_t  mon_h;
    int32_t  dirty_x;
    int32_t  dirty_y;
    int32_t  dirty_w;
    int32_t  dirty_h;
    uint32_t dirty_count;
    uint32_t encode_us;     // Actual GPU NVENC encode time in microseconds
} ChimeraNvencFrameInfo;

// Probes live GPU capabilities. Returns 0 on success.
// out_caps_mask: bit0=h264, bit1=hevc, bit2=yuv444, bit3=rpi, bit4=dxgi_d3d11
CHIMERA_NVENC_API int32_t chimera_nvenc_probe(int32_t* out_api_ver, int32_t* out_caps_mask);

// Opens zero-copy D3D11 DXGI Desktop Duplication + NVENC hardware session. Returns NULL on error.
CHIMERA_NVENC_API void* chimera_nvenc_open(const ChimeraNvencConfig* cfg, char* err_buf, int32_t err_cap);

// Captures next desktop frame directly in GPU VRAM and encodes via NVENC.
// Returns >0 (encoded bytes), 0 (idle timeout, no pixel change), <0 (error).
CHIMERA_NVENC_API int32_t chimera_nvenc_grab_encode(
    void* handle,
    int32_t timeout_ms,
    uint8_t* out_buf,
    uint32_t out_cap,
    ChimeraNvencFrameInfo* out_info
);

// Requests 0.8ms atomic hardware FORCEIDR + SPS/PPS on the very next frame (0 restart, 0 blackout).
CHIMERA_NVENC_API int32_t chimera_nvenc_force_idr(void* handle);

// Reconfigures live NVENC bitrate/VBV in-place via nvEncReconfigureEncoder (0.2ms, 0 restart, 0 blackout).
CHIMERA_NVENC_API int32_t chimera_nvenc_set_bitrate(void* handle, int32_t kbps);

// Reference Picture Invalidation (RPI): invalidates a dropped frame timestamp without needing a heavy IDR spike.
CHIMERA_NVENC_API int32_t chimera_nvenc_invalidate_ref(void* handle, uint64_t ts);

// Cleanly destroys NVENC session and D3D11/DXGI resources.
CHIMERA_NVENC_API void chimera_nvenc_close(void* handle);

#ifdef __cplusplus
}
#endif
