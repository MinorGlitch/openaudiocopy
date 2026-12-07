#include "raw_image.hpp"
#include "windows_common.hpp"
#include <algorithm>
#include <mutex>

namespace oac {
namespace {
class RawStream final : public IStream {
    std::atomic<ULONG> references_{1};
    Plan plan_;
    LeadIn lead_in_;
    RawImage image_;
    std::int64_t position_ = 0;
    std::mutex mutex_;

public:
    RawStream(const Plan& plan, const LeadIn& lead_in)
        : plan_(plan), lead_in_(lead_in), image_(plan, lead_in) {}
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID id, void** value) override {
        if (!value) {
            return E_POINTER;
        }
        *value = nullptr;
        if (id != IID_IUnknown && id != IID_ISequentialStream && id != IID_IStream) {
            return E_NOINTERFACE;
        }
        *value = static_cast<IStream*>(this);
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++references_; }
    ULONG STDMETHODCALLTYPE Release() override {
        auto n = --references_;
        if (!n) {
            delete this;
        }
        return n;
    }
    HRESULT STDMETHODCALLTYPE Read(void* data, ULONG bytes, ULONG* received) override {
        if (received) {
            *received = 0;
        }
        if (!data && bytes) {
            return STG_E_INVALIDPOINTER;
        }
        std::lock_guard<std::mutex> guard(mutex_);
        try {
            auto count =
                static_cast<ULONG>(std::min<std::int64_t>(bytes, image_.size() - position_));
            image_.read(position_, static_cast<char*>(data), count);
            position_ += count;
            if (received) {
                *received = count;
            }
            return count == bytes ? S_OK : S_FALSE;
        } catch (...) {
            return STG_E_READFAULT;
        }
    }
    HRESULT STDMETHODCALLTYPE Seek(
        LARGE_INTEGER move, DWORD origin, ULARGE_INTEGER* result) override {
        std::lock_guard<std::mutex> guard(mutex_);
        auto base = origin == STREAM_SEEK_SET   ? 0
                    : origin == STREAM_SEEK_CUR ? position_
                                                : image_.size();
        if (origin > STREAM_SEEK_END || move.QuadPart < -base ||
            move.QuadPart > image_.size() - base) {
            return STG_E_INVALIDFUNCTION;
        }
        position_ = base + move.QuadPart;
        if (result) {
            result->QuadPart = position_;
        }
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Stat(STATSTG* value, DWORD) override {
        if (!value) {
            return STG_E_INVALIDPOINTER;
        }
        *value = {};
        value->type = STGTY_STREAM;
        value->cbSize.QuadPart = image_.size();
        value->grfMode = STGM_READ;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Clone(IStream** value) override {
        if (!value) {
            return E_POINTER;
        }
        *value = nullptr;
        std::lock_guard<std::mutex> guard(mutex_);
        try {
            auto* copy = new RawStream(plan_, lead_in_);
            copy->position_ = position_;
            *value = copy;
            return S_OK;
        } catch (...) {
            return E_OUTOFMEMORY;
        }
    }
    HRESULT STDMETHODCALLTYPE Write(const void*, ULONG, ULONG*) override {
        return STG_E_ACCESSDENIED;
    }
    HRESULT STDMETHODCALLTYPE SetSize(ULARGE_INTEGER) override { return STG_E_ACCESSDENIED; }
    HRESULT STDMETHODCALLTYPE CopyTo(
        IStream*, ULARGE_INTEGER, ULARGE_INTEGER*, ULARGE_INTEGER*) override {
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE Commit(DWORD) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE Revert() override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE LockRegion(ULARGE_INTEGER, ULARGE_INTEGER, DWORD) override {
        return STG_E_INVALIDFUNCTION;
    }
    HRESULT STDMETHODCALLTYPE UnlockRegion(ULARGE_INTEGER, ULARGE_INTEGER, DWORD) override {
        return STG_E_INVALIDFUNCTION;
    }
};
}  // namespace
Com<IStream> raw_stream(const Plan& plan, const LeadIn& lead_in) {
    Com<IStream> result;
    result.Attach(new RawStream(plan, lead_in));
    return result;
}
}  // namespace oac
