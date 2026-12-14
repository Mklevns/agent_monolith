// In-process diagnostic driver for the installed llama.cpp e985837fb server handlers.
// Non-streaming requests on stdin. No listening socket or tool executor.
#include "arg.h"
#include "server-context.h"
#include <iostream>
#include <poll.h>
#include <unistd.h>

struct backend_guard {
    backend_guard() { llama_backend_init(); }
    ~backend_guard() { llama_backend_free(); }
};

struct loop_guard {
    server_context &ctx;
    std::thread worker;
    explicit loop_guard(server_context &context)
        : ctx(context), worker([this]{ ctx.start_loop(); }) {}
    ~loop_guard() {
        ctx.terminate();
        worker.join();
    }
};

int main(int argc, char **argv) {
    common_init();
    common_params p;
    if (!common_params_parse(argc, argv, p, LLAMA_EXAMPLE_SERVER)) return 2;
    backend_guard backend;
    server_context ctx;
    server_routes routes(p, ctx);
    if (!ctx.load_model(p)) return 3;
    routes.update_meta(ctx);
    loop_guard loop(ctx);
    const std::function<bool()> stop = []{
        pollfd input{STDIN_FILENO, 0, 0};
        return poll(&input, 1, 0) > 0 && (input.revents & (POLLHUP | POLLERR | POLLNVAL));
    };
    std::string line;
    while (std::getline(std::cin, line)) {
        std::string reply;
        try {
            auto j = json::parse(line);
            std::string op = j.at("op");
            auto fn = op=="props" ? routes.get_props : op=="count" ? routes.post_chat_completions_tok :
                op=="chat" ? routes.post_chat_completions :
                op=="tokenize" ? routes.post_tokenize :
                op=="template" ? routes.post_apply_template :
                throw std::invalid_argument("unknown route operation");
            server_http_req req{{}, {}, "", "", j.at("body").dump(), {}, stop};
            auto r = fn(req);
            if (!r) throw std::runtime_error("empty route response");
            if (r->status < 200 || r->status >= 300)
                reply = json{{"error","route failed"},{"status",r->status}}.dump();
            else if (r->data.find_first_not_of(" \t") == std::string::npos)
                reply = R"({"error":"empty route response"})";
            // Preserve duplicate keys for the strict Python decoder.
            else if (r->data.find_first_of("\r\n") != std::string::npos)
                reply = R"({"error":"multi-line route response"})";
            else
                reply = std::move(r->data);
            // The pinned server_http_res supplies a no-op virtual method by default.
            r->on_complete();
        } catch (const std::exception &e) {
            reply = json{{"error",e.what()}}.dump(-1, ' ', false, json::error_handler_t::replace);
        } catch (...) {
            reply = R"({"error":"unknown route failure"})";
        }
        // Commit one frame only after the handler and completion hook have finished.
        if (!(std::cout << reply << std::endl)) return 4;
    }
}
