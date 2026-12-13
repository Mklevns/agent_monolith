// In-process diagnostic driver for the installed llama.cpp e985837fb server handlers.
// Non-streaming requests on stdin. No listening socket or tool executor.
#include "arg.h"
#include "server-context.h"
#include <iostream>
int main(int argc, char **argv) {
    common_init();
    common_params p;
    if (!common_params_parse(argc, argv, p, LLAMA_EXAMPLE_SERVER)) return 2;
    llama_backend_init();
    server_context ctx;
    server_routes routes(p, ctx);
    if (!ctx.load_model(p)) return 3;
    routes.update_meta(ctx);
    std::thread worker([&]{ctx.start_loop();});
    const std::function<bool()> stop = []{return false;};
    std::string line;
    while (std::getline(std::cin, line)) {
        try {
            auto j = json::parse(line);
            std::string op = j.at("op");
            server_http_req req{{}, {}, "", "", j.at("body").dump(), {}, stop};
            auto fn = op=="props" ? routes.get_props : op=="count" ? routes.post_chat_completions_tok :
                op=="chat" ? routes.post_chat_completions :
                op=="tokenize" ? routes.post_tokenize : routes.post_apply_template;
            auto r = fn(req);
            // Preserve duplicate keys for the strict Python decoder.
            if (r->data.find_first_of("\r\n") != std::string::npos)
                std::cout << R"({"error":"multi-line route response"})" << std::endl;
            else
                std::cout << r->data << std::endl;
            r->on_complete();
        } catch (const std::exception &e) {
            std::cout << json{{"error",e.what()}}.dump() << std::endl;
        }
    }
    ctx.terminate();
    worker.join();
}
