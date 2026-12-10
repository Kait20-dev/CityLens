#pragma once

#include <nlohmann/json.hpp>

#include <condition_variable>
#include <deque>
#include <mutex>
#include <thread>

namespace citylens::vision {

using Json = nlohmann::json;

class BackendClient {
public:
    BackendClient(std::string base_url, std::string token);
    void post(const std::string& path, const std::string& body) const;
    Json get(const std::string& path) const;

private:
    std::string request(const std::string& path, const std::string* body) const;
    std::string base_url_;
    std::string token_;
};

std::string url_segment(std::string_view value);

class SendQueue {
public:
    SendQueue(const BackendClient& client, std::size_t capacity);
    ~SendQueue();
    void push(std::string path, const Json& body);
    void finish();
    Json metrics();

private:
    void send();
    void check_error() const;

    const BackendClient& client_;
    const std::size_t capacity_;
    std::mutex mutex_;
    std::condition_variable changed_;
    std::deque<std::pair<std::string, std::string>> pending_;
    std::size_t peak_ = 0;
    bool closed_ = false;
    std::exception_ptr error_;
    std::thread thread_;
};

}  // namespace citylens::vision
