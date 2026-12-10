#include "vision/backend_client.hpp"

#include <curl/curl.h>

#include <algorithm>
#include <chrono>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <syncstream>

namespace citylens::vision {
namespace {

std::size_t append(char* data, std::size_t size, std::size_t count, void* context) {
    auto& buffer = *static_cast<std::string*>(context);
    constexpr std::size_t max_body = 1024 * 1024;
    if (size != 0 && count > (max_body - buffer.size()) / size) {
        return 0;
    }
    const auto length = size * count;
    try {
        buffer.append(data, length);
    } catch (const std::exception&) {
        return 0;
    }
    return length;
}

struct CurlResult {
    CURLcode code;
    long status;
    std::string body;
};

CurlResult attempt(const std::string& url, const std::string& token, const std::string* body) {
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> handle(curl_easy_init(), curl_easy_cleanup);
    if (!handle) {
        throw std::runtime_error("Cannot initialize HTTP request");
    }
    const auto auth = "Authorization: Bearer " + token;
    auto* list = curl_slist_append(nullptr, auth.c_str());
    if (!list) {
        throw std::runtime_error("Cannot allocate HTTP headers");
    }
    std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers(list, curl_slist_free_all);
    if (body && !curl_slist_append(list, "Content-Type: application/json")) {
        throw std::runtime_error("Cannot allocate HTTP headers");
    }
    auto* curl = handle.get();
    std::string response;
    curl_easy_setopt(curl, CURLOPT_PROTOCOLS_STR, "http,https");
    curl_easy_setopt(curl, CURLOPT_URL, url.c_str());
    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers.get());
    curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT_MS, 1200L);
    curl_easy_setopt(curl, CURLOPT_TIMEOUT_MS, 3500L);
    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, append);
    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &response);
    if (body) {
        curl_easy_setopt(curl, CURLOPT_POSTFIELDS, body->data());
        curl_easy_setopt(curl, CURLOPT_POSTFIELDSIZE_LARGE, static_cast<curl_off_t>(body->size()));
    }
    const auto result = curl_easy_perform(curl);
    long status = 0;
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
    return {result, status, std::move(response)};
}

}  // namespace

BackendClient::BackendClient(std::string base_url, std::string token)
    : base_url_(std::move(base_url)), token_(std::move(token)) {
    static const auto initialized = curl_global_init(CURL_GLOBAL_DEFAULT);
    if (initialized != CURLE_OK) {
        throw std::runtime_error("Cannot initialize libcurl");
    }
    if ((!base_url_.starts_with("http://") && !base_url_.starts_with("https://")) ||
        base_url_.find_first_of("?#@\r\n") != std::string::npos ||
        token_.empty() || token_.find_first_of("\r\n") != std::string::npos) {
        throw std::invalid_argument("Invalid backend URL or missing/invalid service token");
    }
    while (base_url_.ends_with('/')) {
        base_url_.pop_back();
    }
}

std::string BackendClient::request(const std::string& path, const std::string* body) const {
    constexpr int max_attempts = 5;
    for (int i = 0; i < max_attempts; ++i) {
        auto result = attempt(base_url_ + "/api/v1" + path, token_, body);
        if (result.code == CURLE_OK && result.status >= 200 && result.status < 300) {
            return std::move(result.body);
        }
        const bool retry = result.code != CURLE_OK || result.status == 408 ||
                           result.status == 429 || result.status >= 500;
        const auto error = result.code == CURLE_OK ? "HTTP " + std::to_string(result.status) :
                                                    curl_easy_strerror(result.code);
        if (!retry || i + 1 == max_attempts) {
            throw std::runtime_error("Backend request " + path + " failed: " + error);
        }
        std::osyncstream(std::cerr) << "Warning: backend " << path << ": " << error << "; retrying\n";
        std::this_thread::sleep_for(std::chrono::milliseconds(200 * (1 << i)));
    }
    throw std::logic_error("HTTP retry loop exhausted");
}

void BackendClient::post(const std::string& path, const std::string& body) const {
    request(path, &body);
}

Json BackendClient::get(const std::string& path) const {
    return Json::parse(request(path, nullptr));
}

std::string url_segment(std::string_view value) {
    std::string result;
    for (const unsigned char c : value) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '_') {
            result += static_cast<char>(c);
        } else {
            constexpr std::string_view hex = "0123456789ABCDEF";
            result += '%';
            result += hex[c >> 4];
            result += hex[c & 15];
        }
    }
    return result;
}

SendQueue::SendQueue(const BackendClient& client, std::size_t capacity)
    : client_(client), capacity_(capacity), thread_(&SendQueue::send, this) {}

SendQueue::~SendQueue() {
    try {
        finish();
    } catch (...) {
        // Явный finish перед выходом возвращает ошибку вызывающему коду.
    }
}

void SendQueue::check_error() const {
    if (error_) {
        std::rethrow_exception(error_);
    }
}

void SendQueue::push(std::string path, const Json& body) {
    auto payload = body.dump();
    std::unique_lock lock(mutex_);
    changed_.wait(lock, [&] { return closed_ || pending_.size() < capacity_; });
    check_error();
    if (closed_) {
        throw std::runtime_error("Send queue is closed");
    }
    pending_.emplace_back(std::move(path), std::move(payload));
    peak_ = std::max(peak_, pending_.size());
    changed_.notify_all();
}

Json SendQueue::metrics() {
    const std::lock_guard lock(mutex_);
    return {{"depth", pending_.size()}, {"peak", peak_}, {"capacity", capacity_}};
}

void SendQueue::finish() {
    {
        std::lock_guard lock(mutex_);
        closed_ = true;
        changed_.notify_all();
    }
    if (thread_.joinable()) {
        thread_.join();
    }
    std::lock_guard lock(mutex_);
    check_error();
}

void SendQueue::send() {
    for (;;) {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, [&] { return closed_ || !pending_.empty(); });
        if (pending_.empty()) {
            return;
        }
        const auto& [path, body] = pending_.front();
        lock.unlock();
        try {
            // Добавление в конец deque сохраняет ссылки на её элементы.
            client_.post(path, body);
        } catch (...) {
            lock.lock();
            error_ = std::current_exception();
            closed_ = true;
            const auto unsent = pending_.size();
            lock.unlock();
            std::osyncstream(std::cerr) << "Backend send failed; " << unsent << " queued messages were not acknowledged\n";
            changed_.notify_all();
            return;
        }
        lock.lock();
        pending_.pop_front();
        changed_.notify_all();
    }
}

}  // namespace citylens::vision
