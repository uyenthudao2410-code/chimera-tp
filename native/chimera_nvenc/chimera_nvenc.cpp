#define CHIMERA_NVENC_EXPORTS
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include <windows.h>
#include <d3d11.h>
#include <d3d10.h>
#include <dxgi1_2.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

#include "include/nvEncodeAPI.h"
#include "chimera_nvenc.h"

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "user32.lib")

namespace {

using FnNvEncodeAPICreateInstance = NVENCSTATUS(NVENCAPI*)(NV_ENCODE_API_FUNCTION_LIST*);
using FnNvEncodeAPIGetMaxSupportedVersion = NVENCSTATUS(NVENCAPI*)(uint32_t*);

static void setErr(char* buf, int32_t cap, const char* msg) {
    if (!buf || cap <= 0) return;
    std::snprintf(buf, static_cast<size_t>(cap), "%s", msg ? msg : "unknown");
}

static void setErrFmt(char* buf, int32_t cap, const char* fmt, int32_t code) {
    if (!buf || cap <= 0) return;
    std::snprintf(buf, static_cast<size_t>(cap), fmt, code);
}

struct NvencDll {
    HMODULE mod = nullptr;
    FnNvEncodeAPICreateInstance createInstance = nullptr;
    FnNvEncodeAPIGetMaxSupportedVersion getMaxVer = nullptr;
    std::mutex mu;

    bool load() {
        std::lock_guard<std::mutex> lk(mu);
        if (createInstance) return true;
        mod = LoadLibraryW(L"nvEncodeAPI64.dll");
        if (!mod) return false;
        createInstance = reinterpret_cast<FnNvEncodeAPICreateInstance>(
            GetProcAddress(mod, "NvEncodeAPICreateInstance")
        );
        getMaxVer = reinterpret_cast<FnNvEncodeAPIGetMaxSupportedVersion>(
            GetProcAddress(mod, "NvEncodeAPIGetMaxSupportedVersion")
        );
        return createInstance != nullptr;
    }
};

static NvencDll g_nvDll;

static bool createDeviceAndOutput(
    int32_t monitorIdx,
    ID3D11Device** outDev,
    ID3D11DeviceContext** outCtx,
    IDXGIOutput1** outOut1,
    RECT* outDesktopRect,
    char* errBuf,
    int32_t errCap
) {
    IDXGIFactory1* fac = nullptr;
    HRESULT hr = CreateDXGIFactory1(__uuidof(IDXGIFactory1), reinterpret_cast<void**>(&fac));
    if (FAILED(hr) || !fac) {
        setErrFmt(errBuf, errCap, "CreateDXGIFactory1 failed: 0x%08X", static_cast<int32_t>(hr));
        return false;
    }

    // Collect all desktop-attached outputs across adapters; prefer NVIDIA adapter (0x10DE) when multiple match
    struct OutputCand {
        IDXGIAdapter1* adapter = nullptr;
        IDXGIOutput* output = nullptr;
        DXGI_OUTPUT_DESC desc{};
        UINT vendorId = 0;
    };
    std::vector<OutputCand> allOutputs;
    for (UINT ai = 0;; ++ai) {
        IDXGIAdapter1* ad = nullptr;
        if (fac->EnumAdapters1(ai, &ad) == DXGI_ERROR_NOT_FOUND) break;
        DXGI_ADAPTER_DESC1 adDesc{};
        ad->GetDesc1(&adDesc);
        for (UINT oi = 0;; ++oi) {
            IDXGIOutput* out = nullptr;
            if (ad->EnumOutputs(oi, &out) == DXGI_ERROR_NOT_FOUND) break;
            DXGI_OUTPUT_DESC od{};
            out->GetDesc(&od);
            if (od.AttachedToDesktop) {
                ad->AddRef();
                allOutputs.push_back(OutputCand{ad, out, od, adDesc.VendorId});
            } else {
                out->Release();
            }
        }
        ad->Release();
    }
    fac->Release();

    if (allOutputs.empty()) {
        setErr(errBuf, errCap, "no_attached_dxgi_output");
        return false;
    }

    // Sort outputs deterministically (primary 0,0 first, then left-to-right)
    std::sort(allOutputs.begin(), allOutputs.end(), [](const OutputCand& a, const OutputCand& b) {
        const bool aPri = (a.desc.DesktopCoordinates.left == 0 && a.desc.DesktopCoordinates.top == 0);
        const bool bPri = (b.desc.DesktopCoordinates.left == 0 && b.desc.DesktopCoordinates.top == 0);
        if (aPri != bPri) return aPri;
        if (a.desc.DesktopCoordinates.left != b.desc.DesktopCoordinates.left)
            return a.desc.DesktopCoordinates.left < b.desc.DesktopCoordinates.left;
        return a.desc.DesktopCoordinates.top < b.desc.DesktopCoordinates.top;
    });

    int32_t pick = monitorIdx;
    if (pick < 0 || pick >= static_cast<int32_t>(allOutputs.size())) pick = 0;
    OutputCand chosen = allOutputs[pick];

    // Release non-chosen refs
    for (size_t i = 0; i < allOutputs.size(); ++i) {
        if (static_cast<int32_t>(i) != pick) {
            allOutputs[i].output->Release();
            allOutputs[i].adapter->Release();
        }
    }

    D3D_FEATURE_LEVEL flOut = D3D_FEATURE_LEVEL_11_0;
    const D3D_FEATURE_LEVEL fls[] = {D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0};
    UINT flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT;
    hr = D3D11CreateDevice(
        chosen.adapter,
        D3D_DRIVER_TYPE_UNKNOWN,
        nullptr,
        flags,
        fls,
        2,
        D3D11_SDK_VERSION,
        outDev,
        &flOut,
        outCtx
    );
    chosen.adapter->Release();
    if (FAILED(hr) || !*outDev || !*outCtx) {
        chosen.output->Release();
        setErrFmt(errBuf, errCap, "D3D11CreateDevice failed: 0x%08X", static_cast<int32_t>(hr));
        return false;
    }

    // Enable D3D11 multithread safety (mandatory when NVENC shares the D3D11 device!)
    ID3D10Multithread* mt = nullptr;
    if (SUCCEEDED((*outDev)->QueryInterface(__uuidof(ID3D10Multithread), reinterpret_cast<void**>(&mt))) && mt) {
        mt->SetMultithreadProtected(TRUE);
        mt->Release();
    }

    hr = chosen.output->QueryInterface(__uuidof(IDXGIOutput1), reinterpret_cast<void**>(outOut1));
    chosen.output->Release();
    if (FAILED(hr) || !*outOut1) {
        (*outCtx)->Release();
        (*outDev)->Release();
        *outCtx = nullptr;
        *outDev = nullptr;
        setErrFmt(errBuf, errCap, "QueryInterface(IDXGIOutput1) failed: 0x%08X", static_cast<int32_t>(hr));
        return false;
    }

    *outDesktopRect = chosen.desc.DesktopCoordinates;
    return true;
}

struct NvencSession {
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    IDXGIOutput1* output1 = nullptr;
    IDXGIOutputDuplication* dupl = nullptr;
    ID3D11Texture2D* encTex = nullptr;

    NV_ENCODE_API_FUNCTION_LIST fn{};
    void* encoder = nullptr;
    NV_ENC_REGISTERED_PTR regRes = nullptr;
    NV_ENC_OUTPUT_PTR bsBuf = nullptr;

    NV_ENC_INITIALIZE_PARAMS initParams{};
    NV_ENC_CONFIG encCfg{};
    GUID codecGuid{};

    RECT monRect{};
    uint32_t width = 0;
    uint32_t height = 0;
    int32_t fps = 60;
    int32_t bitrateKbps = 12000;
    int32_t codecMode = 0; // 0=h264, 1=hevc, 2=h264_444
    bool rpiActive = false;
    bool yuv444Active = false;
    bool hasFirstFrame = false;

    std::atomic<bool> forceIdr{true};
    std::atomic<uint64_t> frameSeq{0};
    std::mutex apiMu;

    std::vector<uint8_t> dirtyBuf;
    std::vector<uint8_t> moveBuf;

    bool recreateDuplication() {
        if (dupl) {
            dupl->Release();
            dupl = nullptr;
        }
        if (!output1 || !device) return false;
        HRESULT hr = output1->DuplicateOutput(device, &dupl);
        return SUCCEEDED(hr) && dupl != nullptr;
    }

    int32_t queryCap(NV_ENC_CAPS cap) {
        if (!encoder || !fn.nvEncGetEncodeCaps) return 0;
        NV_ENC_CAPS_PARAM p{};
        p.version = NV_ENC_CAPS_PARAM_VER;
        p.capsToQuery = cap;
        int val = 0;
        if (fn.nvEncGetEncodeCaps(encoder, codecGuid, &p, &val) != NV_ENC_SUCCESS) return 0;
        return val;
    }

    void destroy() {
        std::lock_guard<std::mutex> lk(apiMu);
        if (encoder) {
            if (bsBuf && fn.nvEncDestroyBitstreamBuffer) {
                fn.nvEncDestroyBitstreamBuffer(encoder, bsBuf);
                bsBuf = nullptr;
            }
            if (regRes && fn.nvEncUnregisterResource) {
                fn.nvEncUnregisterResource(encoder, regRes);
                regRes = nullptr;
            }
            if (fn.nvEncDestroyEncoder) {
                fn.nvEncDestroyEncoder(encoder);
            }
            encoder = nullptr;
        }
        if (encTex) { encTex->Release(); encTex = nullptr; }
        if (dupl) { dupl->Release(); dupl = nullptr; }
        if (output1) { output1->Release(); output1 = nullptr; }
        if (ctx) { ctx->Release(); ctx = nullptr; }
        if (device) { device->Release(); device = nullptr; }
    }
};

} // namespace

extern "C" {

CHIMERA_NVENC_API int32_t chimera_nvenc_probe(int32_t* out_api_ver, int32_t* out_caps_mask) {
    if (out_api_ver) *out_api_ver = 0;
    if (out_caps_mask) *out_caps_mask = 0;
    if (!g_nvDll.load()) return -1;

    uint32_t maxVer = 0;
    if (g_nvDll.getMaxVer && g_nvDll.getMaxVer(&maxVer) == NV_ENC_SUCCESS) {
        if (out_api_ver) *out_api_ver = static_cast<int32_t>(maxVer);
    }

    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    IDXGIOutput1* out1 = nullptr;
    RECT rect{};
    char err[128]{};
    if (!createDeviceAndOutput(0, &dev, &ctx, &out1, &rect, err, sizeof(err))) {
        return -2;
    }

    int32_t mask = (1 << 4); // bit4: DXGI D3D11 present
    NV_ENCODE_API_FUNCTION_LIST fn{};
    fn.version = NV_ENCODE_API_FUNCTION_LIST_VER;
    if (g_nvDll.createInstance(&fn) == NV_ENC_SUCCESS) {
        NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS op{};
        op.version = NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS_VER;
        op.deviceType = NV_ENC_DEVICE_TYPE_DIRECTX;
        op.device = dev;
        op.apiVersion = NVENCAPI_VERSION;
        void* enc = nullptr;
        if (fn.nvEncOpenEncodeSessionEx(&op, &enc) == NV_ENC_SUCCESS && enc) {
            uint32_t nGuids = 0;
            fn.nvEncGetEncodeGUIDCount(enc, &nGuids);
            std::vector<GUID> guids(nGuids);
            if (nGuids > 0) fn.nvEncGetEncodeGUIDs(enc, guids.data(), nGuids, &nGuids);
            auto hasGuid = [&](const GUID& g) {
                for (uint32_t i = 0; i < nGuids; ++i) {
                    if (std::memcmp(&guids[i], &g, sizeof(GUID)) == 0) return true;
                }
                return false;
            };
            if (hasGuid(NV_ENC_CODEC_H264_GUID)) {
                mask |= (1 << 0);
                NV_ENC_CAPS_PARAM cp{};
                cp.version = NV_ENC_CAPS_PARAM_VER;
                int v = 0;
                cp.capsToQuery = NV_ENC_CAPS_SUPPORT_YUV444_ENCODE;
                if (fn.nvEncGetEncodeCaps(enc, NV_ENC_CODEC_H264_GUID, &cp, &v) == NV_ENC_SUCCESS && v > 0) {
                    mask |= (1 << 2);
                }
                v = 0;
                cp.capsToQuery = NV_ENC_CAPS_SUPPORT_REF_PIC_INVALIDATION;
                if (fn.nvEncGetEncodeCaps(enc, NV_ENC_CODEC_H264_GUID, &cp, &v) == NV_ENC_SUCCESS && v > 0) {
                    mask |= (1 << 3);
                }
            }
            if (hasGuid(NV_ENC_CODEC_HEVC_GUID)) {
                mask |= (1 << 1);
            }
            fn.nvEncDestroyEncoder(enc);
        }
    }
    out1->Release();
    ctx->Release();
    dev->Release();
    if (out_caps_mask) *out_caps_mask = mask;
    return (mask & 1) ? 0 : -3;
}

CHIMERA_NVENC_API void* chimera_nvenc_open(const ChimeraNvencConfig* cfg, char* err_buf, int32_t err_cap) {
    if (!cfg) {
        setErr(err_buf, err_cap, "null_config");
        return nullptr;
    }
    if (!g_nvDll.load()) {
        setErr(err_buf, err_cap, "nvEncodeAPI64_dll_load_failed");
        return nullptr;
    }

    auto* s = new NvencSession();
    s->fps = std::clamp(cfg->fps > 0 ? cfg->fps : 60, 15, 144);
    s->bitrateKbps = std::clamp(cfg->bitrate_kbps > 0 ? cfg->bitrate_kbps : 12000, 2400, 28000);
    s->codecMode = cfg->codec;

    if (!createDeviceAndOutput(cfg->monitor_idx, &s->device, &s->ctx, &s->output1, &s->monRect, err_buf, err_cap)) {
        delete s;
        return nullptr;
    }

    s->width = static_cast<uint32_t>(std::max<LONG>(320, s->monRect.right - s->monRect.left)) & ~1u;
    s->height = static_cast<uint32_t>(std::max<LONG>(240, s->monRect.bottom - s->monRect.top)) & ~1u;

    if (!s->recreateDuplication()) {
        setErr(err_buf, err_cap, "DuplicateOutput_failed");
        s->destroy();
        delete s;
        return nullptr;
    }

    // Create persistent GPU-only BGRA texture registered directly with NVENC (0 PCIe copy!)
    D3D11_TEXTURE2D_DESC td{};
    td.Width = s->width;
    td.Height = s->height;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_DEFAULT;
    td.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    HRESULT hr = s->device->CreateTexture2D(&td, nullptr, &s->encTex);
    if (FAILED(hr) || !s->encTex) {
        setErrFmt(err_buf, err_cap, "CreateTexture2D failed: 0x%08X", static_cast<int32_t>(hr));
        s->destroy();
        delete s;
        return nullptr;
    }

    s->fn.version = NV_ENCODE_API_FUNCTION_LIST_VER;
    NVENCSTATUS st = g_nvDll.createInstance(&s->fn);
    if (st != NV_ENC_SUCCESS) {
        setErrFmt(err_buf, err_cap, "NvEncodeAPICreateInstance failed: %d", static_cast<int32_t>(st));
        s->destroy();
        delete s;
        return nullptr;
    }

    NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS openP{};
    openP.version = NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS_VER;
    openP.deviceType = NV_ENC_DEVICE_TYPE_DIRECTX;
    openP.device = s->device;
    openP.apiVersion = NVENCAPI_VERSION;
    st = s->fn.nvEncOpenEncodeSessionEx(&openP, &s->encoder);
    if (st != NV_ENC_SUCCESS || !s->encoder) {
        setErrFmt(err_buf, err_cap, "nvEncOpenEncodeSessionEx failed: %d", static_cast<int32_t>(st));
        s->destroy();
        delete s;
        return nullptr;
    }

    const bool wantHevc = (s->codecMode == 1);
    const bool want444 = (s->codecMode == 2);
    s->codecGuid = wantHevc ? NV_ENC_CODEC_HEVC_GUID : NV_ENC_CODEC_H264_GUID;

    s->yuv444Active = want444 && (s->queryCap(NV_ENC_CAPS_SUPPORT_YUV444_ENCODE) > 0);
    s->rpiActive = (s->queryCap(NV_ENC_CAPS_SUPPORT_REF_PIC_INVALIDATION) > 0);

    NV_ENC_PRESET_CONFIG presetCfg{};
    presetCfg.version = NV_ENC_PRESET_CONFIG_VER;
    presetCfg.presetCfg.version = NV_ENC_CONFIG_VER;
    st = s->fn.nvEncGetEncodePresetConfigEx(
        s->encoder,
        s->codecGuid,
        NV_ENC_PRESET_P3_GUID,
        NV_ENC_TUNING_INFO_ULTRA_LOW_LATENCY,
        &presetCfg
    );
    if (st != NV_ENC_SUCCESS) {
        setErrFmt(err_buf, err_cap, "nvEncGetEncodePresetConfigEx failed: %d", static_cast<int32_t>(st));
        s->destroy();
        delete s;
        return nullptr;
    }

    s->encCfg = presetCfg.presetCfg;
    s->encCfg.version = NV_ENC_CONFIG_VER;
    const uint32_t gop = static_cast<uint32_t>(std::clamp(s->fps, 30, 60));
    s->encCfg.gopLength = gop;
    s->encCfg.frameIntervalP = 1; // 0 B-frames -> 0ms reorder latency!

    const uint32_t avgBr = static_cast<uint32_t>(s->bitrateKbps) * 1000u;
    const uint32_t maxBr = std::max<uint32_t>(4000000u, static_cast<uint32_t>(s->bitrateKbps * 1350.0));
    const uint32_t vbvBuf = std::max<uint32_t>(1200000u, avgBr / 2u);

    s->encCfg.rcParams.version = NV_ENC_RC_PARAMS_VER;
    s->encCfg.rcParams.rateControlMode = NV_ENC_PARAMS_RC_VBR;
    s->encCfg.rcParams.averageBitRate = avgBr;
    s->encCfg.rcParams.maxBitRate = maxBr;
    s->encCfg.rcParams.vbvBufferSize = vbvBuf;
    s->encCfg.rcParams.vbvInitialDelay = vbvBuf;
    s->encCfg.rcParams.enableAQ = 1;
    s->encCfg.rcParams.aqStrength = 8;
    s->encCfg.rcParams.zeroReorderDelay = 1;
    s->encCfg.rcParams.lowDelayKeyFrameScale = 1;
    s->encCfg.rcParams.enableMinQP = 1;
    s->encCfg.rcParams.enableMaxQP = 1;
    s->encCfg.rcParams.minQP = {10, 10, 10};
    s->encCfg.rcParams.maxQP = {26, 26, 26};
    s->encCfg.rcParams.multiPass = NV_ENC_MULTI_PASS_DISABLED;

    if (wantHevc) {
        s->encCfg.profileGUID = NV_ENC_HEVC_PROFILE_MAIN_GUID;
        auto& hc = s->encCfg.encodeCodecConfig.hevcConfig;
        hc.idrPeriod = gop;
        hc.repeatSPSPPS = 1;
        hc.disableSPSPPS = 0;
        hc.outputAUD = 1;
        hc.chromaFormatIDC = 1;
        hc.maxNumRefFramesInDPB = s->rpiActive ? 4 : 2;
        hc.enableLTR = s->rpiActive ? 1 : 0;
        hc.ltrNumFrames = s->rpiActive ? 2 : 0;
    } else {
        s->encCfg.profileGUID = s->yuv444Active ? NV_ENC_H264_PROFILE_HIGH_444_GUID : NV_ENC_H264_PROFILE_HIGH_GUID;
        auto& ac = s->encCfg.encodeCodecConfig.h264Config;
        ac.idrPeriod = gop;
        ac.repeatSPSPPS = 1;
        ac.disableSPSPPS = 0;
        ac.outputAUD = 1;
        ac.chromaFormatIDC = s->yuv444Active ? 3 : 1;
        ac.maxNumRefFrames = s->rpiActive ? 4 : 2;
        ac.enableLTR = s->rpiActive ? 1 : 0;
        ac.ltrNumFrames = s->rpiActive ? 2 : 0;
        ac.entropyCodingMode = NV_ENC_H264_ENTROPY_CODING_MODE_CABAC;
        ac.h264VUIParameters.videoSignalTypePresentFlag = 1;
        ac.h264VUIParameters.videoFullRangeFlag = 0;
        ac.h264VUIParameters.colourDescriptionPresentFlag = 1;
        ac.h264VUIParameters.colourPrimaries = NV_ENC_VUI_COLOR_PRIMARIES_BT709;
        ac.h264VUIParameters.transferCharacteristics = NV_ENC_VUI_TRANSFER_CHARACTERISTIC_BT709;
        ac.h264VUIParameters.colourMatrix = NV_ENC_VUI_MATRIX_COEFFS_BT709;
    }

    s->initParams.version = NV_ENC_INITIALIZE_PARAMS_VER;
    s->initParams.encodeGUID = s->codecGuid;
    s->initParams.presetGUID = NV_ENC_PRESET_P3_GUID;
    s->initParams.tuningInfo = NV_ENC_TUNING_INFO_ULTRA_LOW_LATENCY;
    s->initParams.encodeWidth = s->width;
    s->initParams.encodeHeight = s->height;
    s->initParams.darWidth = s->width;
    s->initParams.darHeight = s->height;
    s->initParams.frameRateNum = static_cast<uint32_t>(s->fps);
    s->initParams.frameRateDen = 1;
    s->initParams.enablePTD = 1;
    s->initParams.enableEncodeAsync = 0;
    s->initParams.maxEncodeWidth = s->width;
    s->initParams.maxEncodeHeight = s->height;
    s->initParams.encodeConfig = &s->encCfg;

    st = s->fn.nvEncInitializeEncoder(s->encoder, &s->initParams);
    if (st != NV_ENC_SUCCESS) {
        setErrFmt(err_buf, err_cap, "nvEncInitializeEncoder failed: %d", static_cast<int32_t>(st));
        s->destroy();
        delete s;
        return nullptr;
    }

    NV_ENC_REGISTER_RESOURCE reg{};
    reg.version = NV_ENC_REGISTER_RESOURCE_VER;
    reg.resourceType = NV_ENC_INPUT_RESOURCE_TYPE_DIRECTX;
    reg.width = s->width;
    reg.height = s->height;
    reg.pitch = 0;
    reg.resourceToRegister = s->encTex;
    reg.bufferFormat = NV_ENC_BUFFER_FORMAT_ARGB; // DXGI_FORMAT_B8G8R8A8_UNORM in little-endian matches NV_ENC_BUFFER_FORMAT_ARGB!
    reg.bufferUsage = NV_ENC_INPUT_IMAGE;
    st = s->fn.nvEncRegisterResource(s->encoder, &reg);
    if (st != NV_ENC_SUCCESS) {
        setErrFmt(err_buf, err_cap, "nvEncRegisterResource failed: %d", static_cast<int32_t>(st));
        s->destroy();
        delete s;
        return nullptr;
    }
    s->regRes = reg.registeredResource;

    NV_ENC_CREATE_BITSTREAM_BUFFER cbs{};
    cbs.version = NV_ENC_CREATE_BITSTREAM_BUFFER_VER;
    st = s->fn.nvEncCreateBitstreamBuffer(s->encoder, &cbs);
    if (st != NV_ENC_SUCCESS) {
        setErrFmt(err_buf, err_cap, "nvEncCreateBitstreamBuffer failed: %d", static_cast<int32_t>(st));
        s->destroy();
        delete s;
        return nullptr;
    }
    s->bsBuf = cbs.bitstreamBuffer;

    return s;
}

CHIMERA_NVENC_API int32_t chimera_nvenc_grab_encode(
    void* handle,
    int32_t timeout_ms,
    uint8_t* out_buf,
    uint32_t out_cap,
    ChimeraNvencFrameInfo* out_info
) {
    if (!handle || !out_buf || out_cap < 64) return -1;
    auto* s = reinterpret_cast<NvencSession*>(handle);

    DXGI_OUTDUPL_FRAME_INFO fi{};
    IDXGIResource* res = nullptr;
    bool gotNewDesktopFrame = false;
    bool isIdleRepeat = false;
    int32_t dirtyX = 0, dirtyY = 0, dirtyW = 0, dirtyH = 0;
    uint32_t dirtyCount = 0;

    if (!s->dupl && !s->recreateDuplication()) {
        return -2;
    }

    HRESULT hr = s->dupl->AcquireNextFrame(
        static_cast<UINT>(std::clamp(timeout_ms, 1, 250)),
        &fi,
        &res
    );
    if (hr == DXGI_ERROR_ACCESS_LOST) {
        if (!s->recreateDuplication()) return -2;
        hr = s->dupl->AcquireNextFrame(16, &fi, &res);
    }

    if (SUCCEEDED(hr) && res) {
        gotNewDesktopFrame = (fi.LastPresentTime.QuadPart != 0) || !s->hasFirstFrame;
        // Extract true GPU hardware dirty rects + move rects from DXGI Desktop Duplication!
        if (fi.TotalMetadataBufferSize > 0) {
            if (s->dirtyBuf.size() < fi.TotalMetadataBufferSize) {
                s->dirtyBuf.resize(fi.TotalMetadataBufferSize);
            }
            UINT req = 0;
            int32_t minX = static_cast<int32_t>(s->width), minY = static_cast<int32_t>(s->height);
            int32_t maxX = 0, maxY = 0;
            if (SUCCEEDED(s->dupl->GetFrameDirtyRects(static_cast<UINT>(s->dirtyBuf.size()), reinterpret_cast<RECT*>(s->dirtyBuf.data()), &req))) {
                const uint32_t cnt = req / sizeof(RECT);
                const RECT* rects = reinterpret_cast<const RECT*>(s->dirtyBuf.data());
                for (uint32_t i = 0; i < cnt; ++i) {
                    minX = std::min<int32_t>(minX, rects[i].left);
                    minY = std::min<int32_t>(minY, rects[i].top);
                    maxX = std::max<int32_t>(maxX, rects[i].right);
                    maxY = std::max<int32_t>(maxY, rects[i].bottom);
                }
                dirtyCount += cnt;
            }
            UINT moveReq = 0;
            if (s->moveBuf.size() < fi.TotalMetadataBufferSize) {
                s->moveBuf.resize(fi.TotalMetadataBufferSize);
            }
            if (SUCCEEDED(s->dupl->GetFrameMoveRects(static_cast<UINT>(s->moveBuf.size()), reinterpret_cast<DXGI_OUTDUPL_MOVE_RECT*>(s->moveBuf.data()), &moveReq))) {
                const uint32_t mcnt = moveReq / sizeof(DXGI_OUTDUPL_MOVE_RECT);
                const auto* mrects = reinterpret_cast<const DXGI_OUTDUPL_MOVE_RECT*>(s->moveBuf.data());
                for (uint32_t i = 0; i < mcnt; ++i) {
                    minX = std::min<int32_t>(minX, mrects[i].DestinationRect.left);
                    minY = std::min<int32_t>(minY, mrects[i].DestinationRect.top);
                    maxX = std::max<int32_t>(maxX, mrects[i].DestinationRect.right);
                    maxY = std::max<int32_t>(maxY, mrects[i].DestinationRect.bottom);
                }
                dirtyCount += mcnt;
            }
            if (dirtyCount > 0 && maxX > minX && maxY > minY) {
                dirtyX = s->monRect.left + std::clamp<int32_t>(minX, 0, static_cast<int32_t>(s->width));
                dirtyY = s->monRect.top + std::clamp<int32_t>(minY, 0, static_cast<int32_t>(s->height));
                dirtyW = std::clamp<int32_t>(maxX - minX, 1, static_cast<int32_t>(s->width));
                dirtyH = std::clamp<int32_t>(maxY - minY, 1, static_cast<int32_t>(s->height));
            }
        }

        if (gotNewDesktopFrame) {
            ID3D11Texture2D* desktopTex = nullptr;
            if (SUCCEEDED(res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&desktopTex))) && desktopTex) {
                D3D11_TEXTURE2D_DESC ddesc{};
                desktopTex->GetDesc(&ddesc);
                if (ddesc.Width == s->width && ddesc.Height == s->height) {
                    s->ctx->CopyResource(s->encTex, desktopTex);
                } else {
                    D3D11_BOX box{0, 0, 0, std::min(ddesc.Width, s->width), std::min(ddesc.Height, s->height), 1};
                    s->ctx->CopySubresourceRegion(s->encTex, 0, 0, 0, 0, desktopTex, 0, &box);
                }
                desktopTex->Release();
                s->hasFirstFrame = true;
            }
        }
        res->Release();
        s->dupl->ReleaseFrame();
    } else if (hr == DXGI_ERROR_WAIT_TIMEOUT) {
        if (s->hasFirstFrame && s->forceIdr.load(std::memory_order_acquire)) {
            isIdleRepeat = true;
        } else {
            return 0; // Static desktop, 0% GPU encode load!
        }
    } else {
        return -3;
    }

    if (!s->hasFirstFrame) return 0;
    if (!gotNewDesktopFrame && !isIdleRepeat && !s->forceIdr.load(std::memory_order_acquire)) {
        return 0;
    }

    const auto t0 = std::chrono::steady_clock::now();
    std::lock_guard<std::mutex> lk(s->apiMu);

    NV_ENC_MAP_INPUT_RESOURCE mapP{};
    mapP.version = NV_ENC_MAP_INPUT_RESOURCE_VER;
    mapP.registeredResource = s->regRes;
    NVENCSTATUS st = s->fn.nvEncMapInputResource(s->encoder, &mapP);
    if (st != NV_ENC_SUCCESS) return -10;

    const bool doForceIdr = s->forceIdr.exchange(false, std::memory_order_acq_rel);
    const uint64_t ts = s->frameSeq.fetch_add(1, std::memory_order_relaxed) + 1;

    NV_ENC_PIC_PARAMS pic{};
    pic.version = NV_ENC_PIC_PARAMS_VER;
    pic.inputWidth = s->width;
    pic.inputHeight = s->height;
    pic.inputPitch = 0;
    pic.inputBuffer = mapP.mappedResource;
    pic.outputBitstream = s->bsBuf;
    pic.bufferFmt = mapP.mappedBufferFmt;
    pic.pictureStruct = NV_ENC_PIC_STRUCT_FRAME;
    pic.inputTimeStamp = ts;
    pic.frameIdx = static_cast<uint32_t>(ts);
    if (doForceIdr) {
        pic.encodePicFlags = NV_ENC_PIC_FLAG_FORCEIDR | NV_ENC_PIC_FLAG_OUTPUT_SPSPPS;
    }

    st = s->fn.nvEncEncodePicture(s->encoder, &pic);
    if (st != NV_ENC_SUCCESS) {
        s->fn.nvEncUnmapInputResource(s->encoder, mapP.mappedResource);
        return -11;
    }

    NV_ENC_LOCK_BITSTREAM lb{};
    lb.version = NV_ENC_LOCK_BITSTREAM_VER;
    lb.outputBitstream = s->bsBuf;
    st = s->fn.nvEncLockBitstream(s->encoder, &lb);
    if (st != NV_ENC_SUCCESS) {
        s->fn.nvEncUnmapInputResource(s->encoder, mapP.mappedResource);
        return -12;
    }

    uint32_t nBytes = lb.bitstreamSizeInBytes;
    int32_t ret = -13;
    if (nBytes <= out_cap && lb.bitstreamBufferPtr) {
        std::memcpy(out_buf, lb.bitstreamBufferPtr, nBytes);
        ret = static_cast<int32_t>(nBytes);
    }

    const bool isKey = (lb.pictureType == NV_ENC_PIC_TYPE_IDR || lb.pictureType == NV_ENC_PIC_TYPE_I);
    const uint64_t outTs = lb.outputTimeStamp;
    s->fn.nvEncUnlockBitstream(s->encoder, s->bsBuf);
    s->fn.nvEncUnmapInputResource(s->encoder, mapP.mappedResource);

    const auto encUs = static_cast<uint32_t>(
        std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now() - t0).count()
    );

    if (out_info && ret > 0) {
        uint32_t fl = 0;
        if (isKey) fl |= 1u << 0;
        if (dirtyCount > 0 && dirtyW > 0 && dirtyH > 0) fl |= 1u << 1;
        if (isIdleRepeat) fl |= 1u << 2;
        if (s->rpiActive) fl |= 1u << 3;
        if (s->yuv444Active) fl |= 1u << 4;
        out_info->bytes_written = nBytes;
        out_info->flags = fl;
        out_info->timestamp = outTs;
        out_info->mon_left = s->monRect.left;
        out_info->mon_top = s->monRect.top;
        out_info->mon_w = static_cast<int32_t>(s->width);
        out_info->mon_h = static_cast<int32_t>(s->height);
        out_info->dirty_x = dirtyX;
        out_info->dirty_y = dirtyY;
        out_info->dirty_w = dirtyW;
        out_info->dirty_h = dirtyH;
        out_info->dirty_count = dirtyCount;
        out_info->encode_us = encUs;
    }
    return ret;
}

CHIMERA_NVENC_API int32_t chimera_nvenc_force_idr(void* handle) {
    if (!handle) return -1;
    auto* s = reinterpret_cast<NvencSession*>(handle);
    s->forceIdr.store(true, std::memory_order_release);
    return 0;
}

CHIMERA_NVENC_API int32_t chimera_nvenc_set_bitrate(void* handle, int32_t kbps) {
    if (!handle) return -1;
    auto* s = reinterpret_cast<NvencSession*>(handle);
    const int32_t clamped = std::clamp(kbps, 2400, 28000);
    std::lock_guard<std::mutex> lk(s->apiMu);
    if (!s->encoder || !s->fn.nvEncReconfigureEncoder) return -2;
    if (clamped == s->bitrateKbps) return 0;

    const uint32_t avgBr = static_cast<uint32_t>(clamped) * 1000u;
    const uint32_t maxBr = std::max<uint32_t>(4000000u, static_cast<uint32_t>(clamped * 1350.0));
    const uint32_t vbvBuf = std::max<uint32_t>(1200000u, avgBr / 2u);

    s->encCfg.rcParams.averageBitRate = avgBr;
    s->encCfg.rcParams.maxBitRate = maxBr;
    s->encCfg.rcParams.vbvBufferSize = vbvBuf;
    s->encCfg.rcParams.vbvInitialDelay = vbvBuf;

    NV_ENC_RECONFIGURE_PARAMS rec{};
    rec.version = NV_ENC_RECONFIGURE_PARAMS_VER;
    rec.reInitEncodeParams = s->initParams;
    rec.reInitEncodeParams.encodeConfig = &s->encCfg;
    rec.resetEncoder = 0; // 0.2ms seamless live reconfigure — ZERO reset, ZERO blackout!
    rec.forceIDR = 0;

    NVENCSTATUS st = s->fn.nvEncReconfigureEncoder(s->encoder, &rec);
    if (st != NV_ENC_SUCCESS) return -static_cast<int32_t>(st);
    s->bitrateKbps = clamped;
    return 0;
}

CHIMERA_NVENC_API int32_t chimera_nvenc_invalidate_ref(void* handle, uint64_t ts) {
    if (!handle) return -1;
    auto* s = reinterpret_cast<NvencSession*>(handle);
    std::lock_guard<std::mutex> lk(s->apiMu);
    if (!s->encoder || !s->rpiActive || !s->fn.nvEncInvalidateRefFrames) return -2;
    NVENCSTATUS st = s->fn.nvEncInvalidateRefFrames(s->encoder, ts);
    return (st == NV_ENC_SUCCESS) ? 0 : -static_cast<int32_t>(st);
}

CHIMERA_NVENC_API void chimera_nvenc_close(void* handle) {
    if (!handle) return;
    auto* s = reinterpret_cast<NvencSession*>(handle);
    s->destroy();
    delete s;
}

} // extern "C"
