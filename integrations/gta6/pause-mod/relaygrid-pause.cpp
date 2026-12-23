// relaygrid-pause.asi: adds a "RelayGrid" button of its own to GTA VI's pause menu, which opens a
// full-screen page (VISE plugin, SDK 0.9.5 / ABI 1.10, game build 1.0.2.1 only). The Store is not touched.
//
// The page shows the RelayGrid server's status, the machines, recent changes, the synced folders and
// their files. It only ever reads (GET requests). The server addresses and token come from
// %LOCALAPPDATA%\RelayGrid\config.json, which the tray app writes, so nothing secret is stored here.
//
// Threads: the game's UI thread runs the detours, the overlay thread calls on_hud, the script
// thread calls on_tick; input_loop and net_loop are ours. Shared state is behind g.m.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <winhttp.h>

#include <vise.hpp>

#include <algorithm>
#include <atomic>
#include <climits>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <map>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

namespace {

// ---------------------------------------------------------------- JSON (just enough to read our own server)
struct Json {
    enum Kind { Null, Bool, Num, Str, Arr, Obj } kind = Null;
    double num = 0;
    std::string str;
    std::vector<Json> arr;
    std::map<std::string, Json> obj;

    const Json& operator[](const char* k) const {
        static const Json none;
        const auto it = obj.find(k);
        return it == obj.end() ? none : it->second;
    }
    bool truthy() const { return kind == Bool && num != 0; }
};

class Parser {
public:
    explicit Parser(std::string_view s) : s_(s) {}
    bool parse(Json& out) {
        if (!value(out, 0)) return false;
        ws();
        return i_ == s_.size();
    }

private:
    std::string_view s_;
    std::size_t i_ = 0;

    void ws() { while (i_ < s_.size() && (s_[i_] == ' ' || s_[i_] == '\n' || s_[i_] == '\r' || s_[i_] == '\t')) ++i_; }
    bool eat(char c) { ws(); if (i_ < s_.size() && s_[i_] == c) { ++i_; return true; } return false; }
    bool word(std::string_view w) { if (s_.substr(i_, w.size()) != w) return false; i_ += w.size(); return true; }

    bool value(Json& o, int depth) {
        if (depth > 24) return false;
        ws();
        if (i_ >= s_.size()) return false;
        const char c = s_[i_];
        if (c == '{') {
            ++i_; o.kind = Json::Obj;
            if (eat('}')) return true;
            do {
                std::string k; ws();
                if (!string(k) || !eat(':') || !value(o.obj[k], depth + 1)) return false;
            } while (eat(','));
            return eat('}');
        }
        if (c == '[') {
            ++i_; o.kind = Json::Arr;
            if (eat(']')) return true;
            do {
                o.arr.emplace_back();
                if (!value(o.arr.back(), depth + 1)) return false;
            } while (eat(','));
            return eat(']');
        }
        if (c == '"') { o.kind = Json::Str; return string(o.str); }
        if (c == 't') { o.kind = Json::Bool; o.num = 1; return word("true"); }
        if (c == 'f') { o.kind = Json::Bool; return word("false"); }
        if (c == 'n') return word("null");
        const std::size_t b = i_;
        while (i_ < s_.size() && (std::isdigit(static_cast<unsigned char>(s_[i_])) || std::strchr("+-.eE", s_[i_]))) ++i_;
        if (b == i_) return false;
        o.kind = Json::Num;
        o.num = std::strtod(std::string(s_.substr(b, i_ - b)).c_str(), nullptr);
        return true;
    }
    bool hex4(unsigned& v) {
        if (i_ + 4 > s_.size()) return false;
        v = 0;
        for (int k = 0; k < 4; ++k) {
            const char h = s_[i_++];
            v <<= 4;
            if (h >= '0' && h <= '9') v |= h - '0';
            else if (h >= 'a' && h <= 'f') v |= h - 'a' + 10;
            else if (h >= 'A' && h <= 'F') v |= h - 'A' + 10;
            else return false;
        }
        return true;
    }
    static void utf8(std::string& o, unsigned c) {
        if (c < 0x80) o += static_cast<char>(c);
        else if (c < 0x800) { o += static_cast<char>(0xC0 | c >> 6); o += static_cast<char>(0x80 | (c & 63)); }
        else if (c < 0x10000) { o += static_cast<char>(0xE0 | c >> 12); o += static_cast<char>(0x80 | (c >> 6 & 63)); o += static_cast<char>(0x80 | (c & 63)); }
        else { o += static_cast<char>(0xF0 | c >> 18); o += static_cast<char>(0x80 | (c >> 12 & 63)); o += static_cast<char>(0x80 | (c >> 6 & 63)); o += static_cast<char>(0x80 | (c & 63)); }
    }
    bool string(std::string& o) {
        if (i_ >= s_.size() || s_[i_] != '"') return false;
        ++i_;
        while (i_ < s_.size()) {
            const char c = s_[i_++];
            if (c == '"') return true;
            if (c != '\\') { o += c; continue; }
            if (i_ >= s_.size()) return false;
            const char e = s_[i_++];
            switch (e) {
            case 'n': o += '\n'; break;
            case 't': o += '\t'; break;
            case 'r': case 'b': case 'f': break;
            case 'u': {
                unsigned u = 0;
                if (!hex4(u)) return false;
                if (u >= 0xD800 && u < 0xDC00 && s_.substr(i_, 2) == "\\u") {
                    unsigned lo = 0; i_ += 2;
                    if (!hex4(lo)) return false;
                    u = 0x10000 + ((u - 0xD800) << 10) + (lo - 0xDC00);
                }
                utf8(o, u);
                break;
            }
            default: o += e;
            }
        }
        return false;
    }
};

// ---------------------------------------------------------------- state
struct Device { std::string name, status; double seen = 0; bool online = false; };
struct Folder { std::string id, name, launcher, launcher_name, device; double files = 0, size = 0, updated = 0; };
struct File { std::string path, device; double size = 0, updated = 0; };
struct Change { std::string path, launcher, folder, device; double when = 0; bool deleted = false; };
struct Group { // files one machine changed together in one folder
    std::string launcher, folder, device, names;
    double when = 0, end = 0;
    int updates = 0, deletions = 0;
};
struct Hit { // something the mouse can press, in page units
    enum Kind { TAB, CLOSE, FOLDER, FILE, FOLDER_BAR, FILE_BAR, CHANGE_BAR };
    float x, y, w, h;
    Kind kind;
    int index;
};

struct State {
    std::mutex m;
    std::condition_variable cv;
    vise::Host host{nullptr};
    vise_handle_t row{}, hud{}, tick{}, hooks[3]{};
    std::thread input_thread, net_thread;
    bool stop = false;

    // page
    bool visible = false;    // drawn
    bool closing = false;    // hidden, but still swallowing the Back press that closed it
    ULONGLONG opened = 0, closed = 0;
    ULONGLONG tab_at = 0;
    int tab = 0;             // 0 overview, 1 files, 2 activity, 3 storage
    int pane = 0;            // files tab: 0 folders, 1 files
    int sel = 0, scroll = 0, file_sel = 0, file_scroll = 0, change_scroll = 0;
    int folders_fit = 8, files_fit = 8, changes_fit = 8; // set by the overlay from the space it has
    bool pad = false;        // last used: decides which button names are shown

    // mouse, in page units
    float mx = 0, my = 0, unit_w = 1920;
    bool mouse_on = false, os_cursor = false;
    POINT mouse_from{LONG_MIN, 0};
    int drag = -1;           // the scrollbar being held
    std::vector<Hit> hits;

    // data
    bool have = false, refresh = false;
    std::string error, server, name = "Sync server"; // name: what the server calls itself
    double server_now = 0, free_bytes = 0, stored_bytes = 0, rev = 0;
    ULONGLONG got_at = 0;
    bool lock_held = false;
    std::string lock_device;
    std::vector<Device> devices;
    std::vector<Folder> folders;
    std::vector<Group> groups;
    double disk_total = 0, versions = 0;
    std::map<std::string, std::vector<double>> activity;
    std::vector<File> files;
    std::string loaded_key, wanted_key; // launcher/folder
    bool files_loaded = false;
    std::string files_error;
};
State& g = *new State; // never destroyed: the game may exit without calling vise_plugin_shutdown
std::atomic<ULONGLONG> g_last_tick{0};
std::atomic<ULONGLONG> g_last_accept{0};
std::atomic<bool> g_page{false};       // page up, or still swallowing the press that closed it
uint64_t g_base = 0;                   // game image
std::atomic<bool> g_ticks_stop_in_menu{false};
std::atomic<int> g_ticks_since_open{0};

void log(vise_log_level_t level, const std::string& s) { g.host.log(level, "relaygrid-pause: " + s); }

// ---------------------------------------------------------------- input
#ifdef RELAYGRID_TEST
extern "C" __declspec(dllexport) POINT test_mouse{0, 0};
extern "C" __declspec(dllexport) int test_click = 0;
#endif
using XInputGetStateFn = DWORD(WINAPI*)(DWORD, void*);
struct XState { DWORD packet; WORD buttons; BYTE lt, rt; SHORT lx, ly, rx, ry; };

enum : unsigned { UP = 1, DOWN = 2, BACK = 4, ACCEPT = 8, PGUP = 16, PGDN = 32, QUIT = 64, LEFT_ = 128, RIGHT_ = 256,
                PREV = 512, NEXT = 1024, CLICK = 2048 };
std::atomic<bool> g_pad{false};

XInputGetStateFn xinput() {
    static const XInputGetStateFn fn = [] {
        // Only the module the game already uses; nothing extra is loaded.
        for (const wchar_t* n : {L"xinput1_4.dll", L"xinput9_1_0.dll", L"xinput1_3.dll"}) {
            HMODULE h = nullptr;
            if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_PIN, n, &h) && h)
                if (auto p = GetProcAddress(h, "XInputGetState")) return reinterpret_cast<XInputGetStateFn>(p);
        }
        return XInputGetStateFn{nullptr};
    }();
    return fn;
}

unsigned read_input() {
    unsigned b = 0;
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
#ifndef RELAYGRID_TEST
    if (pid != GetCurrentProcessId()) return 0;
#endif
    const auto key = [](int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; };
    if (key(VK_UP) || key('W')) b |= UP;
    if (key(VK_DOWN) || key('S')) b |= DOWN;
    if (key(VK_LEFT) || key('A')) b |= LEFT_;
    if (key(VK_RIGHT) || key('D')) b |= RIGHT_;
    if (key('Q')) b |= PREV;
    if (key('E') || key(VK_TAB)) b |= NEXT;
    if (key(VK_RBUTTON)) b |= BACK;
    if (key(VK_LBUTTON)) b |= CLICK;
#ifdef RELAYGRID_TEST
    if (test_click) b |= CLICK;
#endif
    if (key(VK_PRIOR)) b |= PGUP;
    if (key(VK_NEXT)) b |= PGDN;
    if (key(VK_ESCAPE) || key(VK_BACK)) b |= BACK;
    if (key(VK_RETURN)) b |= ACCEPT;
    const unsigned keys = b;
    if (auto fn = xinput()) {
        for (DWORD i = 0; i < 4; ++i) {
            XState s{};
            if (fn(i, &s) != ERROR_SUCCESS) continue;
            if ((s.buttons & 0x0001) || s.ly > 18000) b |= UP;
            if ((s.buttons & 0x0002) || s.ly < -18000) b |= DOWN;
            if ((s.buttons & 0x0004) || s.lx < -18000) b |= LEFT_;
            if ((s.buttons & 0x0008) || s.lx > 18000) b |= RIGHT_;
            if (s.buttons & 0x0100) b |= PREV;   // LB
            if (s.buttons & 0x0200) b |= NEXT;   // RB
            if (s.lt > 100) b |= PGUP;
            if (s.rt > 100) b |= PGDN;
            if (s.buttons & 0x1000) b |= ACCEPT; // A
            if (s.buttons & 0x2000) b |= BACK;   // B
            if (s.buttons & 0x0010) b |= QUIT;   // Start
            break;
        }
    }
    if (keys) g_pad = false;
    else if (b) g_pad = true;
    if (b & (ACCEPT | CLICK)) g_last_accept = GetTickCount64();
    return b;
}

void close_locked() {
    if (!g.visible) return;
    g.visible = false;
    g.closing = true;
    g.closed = GetTickCount64();
}

// Asks for the files of the selected folder, unless they are here or on their way.
void want_files_locked() {
    if (g.tab != 1 || g.sel < 0 || g.sel >= static_cast<int>(g.folders.size())) return;
    const Folder& f = g.folders[g.sel];
    const std::string key = f.launcher + "/" + f.id;
    if (g.wanted_key == key) return;
    g.wanted_key = key;
    g.files_loaded = false;
    g.files_error.clear();
    g.file_sel = g.file_scroll = 0;
    g.refresh = true;
    g.cv.notify_all();
}

void move_locked(int by) {
    if (g.tab == 0 || g.tab == 3) return;
    if (g.tab == 2) { g.change_scroll = std::clamp(g.change_scroll + by, 0, std::max(0, static_cast<int>(g.groups.size()) - g.changes_fit)); return; }
    const bool files = g.pane == 1;
    int& sel = files ? g.file_sel : g.sel;
    int& scroll = files ? g.file_scroll : g.scroll;
    const int n = static_cast<int>(files ? g.files.size() : g.folders.size()), fit = files ? g.files_fit : g.folders_fit;
    if (n == 0) return;
    sel = std::clamp(sel + by, 0, n - 1);
    scroll = std::clamp(scroll, std::max(0, sel - fit + 1), sel);
    want_files_locked();
}
int page_locked() { return g.tab == 2 ? g.changes_fit : g.pane == 1 ? g.files_fit : g.folders_fit; }

void tab_locked(int to) {
    to = std::clamp(to, 0, 3);
    if (to == g.tab) return;
    g.tab = to;
    g.pane = 0;
    g.tab_at = GetTickCount64();
    want_files_locked();
}

void read_mouse_locked() {
#ifdef RELAYGRID_TEST
    POINT c = test_mouse;
    const float height = 1080;
#else
    const HWND w = GetForegroundWindow();
    DWORD pid = 0;
    GetWindowThreadProcessId(w, &pid);
    POINT c{};
    RECT rc{};
    if (pid != GetCurrentProcessId() || !GetCursorPos(&c) || !ScreenToClient(w, &c) || !GetClientRect(w, &rc) || rc.bottom < 1) return;
    const float height = static_cast<float>(rc.bottom);
#endif
    if (g.mouse_from.x == LONG_MIN) g.mouse_from = c;
    if (std::abs(c.x - g.mouse_from.x) + std::abs(c.y - g.mouse_from.y) > 3) g.mouse_on = true;
    g.mx = c.x * 1080.f / height;
    g.my = c.y * 1080.f / height;
    CURSORINFO ci{};
    ci.cbSize = sizeof ci;
    g.os_cursor = GetCursorInfo(&ci) && (ci.flags & CURSOR_SHOWING);
#ifdef RELAYGRID_TEST
    g.os_cursor = false;
#endif
}

void drag_locked() {
    for (const Hit& h : g.hits) {
        if (h.kind != g.drag) continue;
        const float at = std::clamp((g.my - h.y) / h.h, 0.f, 1.f);
        const auto to = [&](int total, int fit) { return std::clamp(static_cast<int>(at * total - fit / 2.f + .5f), 0, std::max(0, total - fit)); };
        if (h.kind == Hit::FOLDER_BAR) g.scroll = to(static_cast<int>(g.folders.size()), g.folders_fit);
        if (h.kind == Hit::FILE_BAR) g.file_scroll = to(static_cast<int>(g.files.size()), g.files_fit);
        if (h.kind == Hit::CHANGE_BAR) g.change_scroll = to(static_cast<int>(g.groups.size()), g.changes_fit);
        return;
    }
}

void click_locked() {
    if (!g.mouse_on) return;
    for (auto h = g.hits.rbegin(); h != g.hits.rend(); ++h) {
        if (g.mx < h->x || g.mx >= h->x + h->w || g.my < h->y || g.my >= h->y + h->h) continue;
        switch (h->kind) {
        case Hit::TAB: tab_locked(h->index); break;
        case Hit::CLOSE: close_locked(); break;
        case Hit::FOLDER: g.pane = 0; g.sel = h->index; move_locked(0); break;
        case Hit::FILE: g.pane = 1; g.file_sel = h->index; move_locked(0); break;
        default: g.drag = h->kind; break;
        }
        return;
    }
}

void input_loop() {
    unsigned prev = ~0u; // buttons held when the page opens do not count as presses
    ULONGLONG repeat_at = 0;
    for (;;) {
        {
            std::unique_lock lk(g.m);
            if (!g.visible && !g.closing) {
                g.cv.wait(lk, [] { return g.stop || g.visible || g.closing; });
                prev = ~0u;
            }
            if (g.stop) return;
        }
        const unsigned now = read_input();
        const ULONGLONG t = GetTickCount64();
        {
            std::lock_guard lk(g.m);
            if (g.visible) {
                const unsigned pressed = now & ~prev;
                read_mouse_locked();
                g.pad = g_pad;
                if (!(now & CLICK)) g.drag = -1;
                if (pressed & CLICK) click_locked();
                if (g.drag >= 0) drag_locked();
                if (pressed & PREV) tab_locked(g.tab - 1);
                if (pressed & NEXT) tab_locked(g.tab + 1);
                if (pressed & LEFT_) { if (g.tab == 1 && g.pane == 1) g.pane = 0; else tab_locked(g.tab - 1); }
                if (pressed & (RIGHT_ | ACCEPT)) {
                    if (g.tab == 1 && g.pane == 0 && g.files_loaded && !g.files.empty()) g.pane = 1;
                    else if ((pressed & RIGHT_) && g.tab != 1) tab_locked(g.tab + 1);
                }
                if (pressed & QUIT) close_locked();
                else if (pressed & BACK) {
                    if (g.tab == 1 && g.pane == 1) g.pane = 0;
                    else close_locked();
                }
                constexpr unsigned nav = UP | DOWN | PGUP | PGDN;
                unsigned go = pressed & nav;
                if (go) repeat_at = t + 380;
                else if ((now & nav) && t >= repeat_at) { go = now & prev & nav; repeat_at = t + 70; }
                if (go & UP) move_locked(-1);
                if (go & DOWN) move_locked(1);
                if (go & PGUP) move_locked(-page_locked());
                if (go & PGDN) move_locked(page_locked());
            } else if (g.closing && (now & (BACK | QUIT | ACCEPT | CLICK))) {
                g.closed = t;
            } else if (g.closing && t - g.closed > 200) {
                // Hand the menu back only a moment after the button is up, or the game would act on the same press.
                g.closing = false;
                g_page = false;
            }
        }
        prev = now;
        Sleep(12);
    }
}

// ---------------------------------------------------------------- network
std::wstring widen(const std::string& s) {
    const int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), w.data(), n);
    return w;
}

struct Net {
    HINTERNET session = nullptr;
    std::vector<std::string> servers;
    std::string token;
    std::size_t good = 0; // the address that answered last

    bool load_config() {
        wchar_t base[MAX_PATH]{};
        if (!GetEnvironmentVariableW(L"LOCALAPPDATA", base, MAX_PATH)) return false;
        FILE* f = nullptr;
        for (const wchar_t* home : {L"\\RelayGrid", L"\\GTA6Sync"}) // the second is its name before 3.0
            if (_wfopen_s(&f, (std::wstring(base) + home + L"\\config.json").c_str(), L"rb") == 0 && f) break;
        if (!f) return false;
        std::string s;
        char buf[4096];
        for (std::size_t n; (n = fread(buf, 1, sizeof buf, f)) > 0 && s.size() < 65536;) s.append(buf, n);
        fclose(f);
        if (s.starts_with("\xEF\xBB\xBF")) s.erase(0, 3);
        Json j;
        if (!Parser(s).parse(j)) return false;
        servers.clear();
        for (const auto& v : j["servers"].arr) if (!v.str.empty()) servers.push_back(v.str);
        token = j["token"].str;
        return !servers.empty() && !token.empty();
    }

    // HTTP status, or 0 when the server could not be reached.
    DWORD get(const std::string& server, const std::string& path, std::string& body) {
        body.clear();
        const std::wstring url = widen(server + path);
        URL_COMPONENTS u{};
        wchar_t host[256]{}, full[2048]{};
        u.dwStructSize = sizeof u;
        u.lpszHostName = host; u.dwHostNameLength = 256;
        u.lpszUrlPath = full; u.dwUrlPathLength = 2048;
        if (!WinHttpCrackUrl(url.c_str(), 0, 0, &u)) return 0;
        DWORD status = 0;
        if (HINTERNET c = WinHttpConnect(session, host, u.nPort, 0)) {
            if (HINTERNET r = WinHttpOpenRequest(c, L"GET", full, nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES,
                                                 u.nScheme == INTERNET_SCHEME_HTTPS ? WINHTTP_FLAG_SECURE : 0)) {
                // Never follow a redirect: the token must not travel to another host.
                DWORD never = WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
                WinHttpSetOption(r, WINHTTP_OPTION_REDIRECT_POLICY, &never, sizeof never);
                WinHttpSetTimeouts(r, 1500, 1500, 3000, 5000);
                const std::wstring auth = L"Authorization: Bearer " + widen(token);
                if (WinHttpSendRequest(r, auth.c_str(), static_cast<DWORD>(-1), WINHTTP_NO_REQUEST_DATA, 0, 0, 0) &&
                    WinHttpReceiveResponse(r, nullptr)) {
                    DWORD len = sizeof status;
                    WinHttpQueryHeaders(r, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, nullptr, &status, &len, nullptr);
                    char buf[8192];
                    DWORD n = 0;
                    bool complete = true;
                    for (;;) {
                        if (!WinHttpReadData(r, buf, sizeof buf, &n)) { complete = false; break; }
                        if (n == 0) break;
                        body.append(buf, n);
                        if (body.size() > (8u << 20)) { complete = false; break; }
                    }
                    if (!complete) status = 0;
                }
                WinHttpCloseHandle(r);
            }
            WinHttpCloseHandle(c);
        }
        return status;
    }

    DWORD get_any(const std::string& path, std::string& body, std::string& used) {
        for (std::size_t i = 0; i < servers.size(); ++i) {
            const std::size_t k = (good + i) % servers.size();
            if (const DWORD st = get(servers[k], path, body)) { good = k; used = servers[k]; return st; }
        }
        return 0;
    }
};

std::string explain(DWORD st) {
    if (st == 0) return "No sync server can be reached. Is it on, and is this PC on the right network?";
    if (st == 401) return "The server refused this machine's token (401).";
    return "The server answered with an error (" + std::to_string(st) + ").";
}

// The name with the folder it is in: save files are called just "0", "1" and "manifest".
std::string short_path(const std::string& p) {
    const auto a = p.find_last_of('/');
    if (a == std::string::npos || a == 0) return p;
    const auto b = p.find_last_of('/', a - 1);
    return b == std::string::npos ? p : p.substr(b + 1);
}

void fetch_overview(Net& net) {
    std::string body, used;
    const DWORD st = net.get_any("/api/v1/overview", body, used);
    Json j;
    std::string err;
    if (st != 200) err = explain(st);
    else if (!Parser(body).parse(j)) err = "The server sent something this mod can't read.";
    std::lock_guard lk(g.m);
    g.error = err;
    if (!err.empty()) return;
    g.server = used;
    if (!j["server"]["name"].str.empty()) g.name = j["server"]["name"].str;
    g.server_now = j["now"].num;
    g.got_at = GetTickCount64();
    g.rev = j["rev"].num;
    g.lock_held = j["lock"]["held"].truthy();
    g.lock_device = j["lock"]["device"].str;
    g.free_bytes = j["storage"]["disk_free"].num;
    g.stored_bytes = j["storage"]["stored_bytes"].num;
    g.disk_total = j["storage"]["disk_total"].num;
    g.versions = j["storage"]["versions"].num;
    g.devices.clear();
    for (const auto& d : j["devices"].arr)
        g.devices.push_back({d["name"].str, d["status"].str, d["seen"].num, d["online"].truthy()});
    g.folders.clear();
    for (const auto& l : j["launchers"].arr)
        for (const auto& f : l["folders"].arr)
            g.folders.push_back({f["id"].str, f["name"].str, l["id"].str, l["name"].str.empty() ? l["id"].str : l["name"].str, f["device"].str, f["files"].num, f["size"].num, f["updated"].num});
    g.groups.clear();
    std::vector<Change> items;
    const auto flush = [&] { // the group being read gets its line of names
        if (items.empty()) return;
        std::string& names = g.groups.back().names;
        std::vector<std::string> each;
        for (const auto& c : items)
            if (const std::string q = short_path(c.path); std::find(each.begin(), each.end(), q) == each.end()) each.push_back(q);
        const std::size_t show = each.size() > 4 ? 3 : each.size();
        for (std::size_t i = 0; i < show; ++i) names += (i ? ", " : "") + each[i];
        if (each.size() > show) names += " and " + std::to_string(each.size() - show) + " more";
        items.clear();
    };
    for (const auto& c : j["recent"].arr) {
        const Change x{c["path"].str, c["launcher"].str, c["folder"].str, c["device"].str, c["updated"].num, c["deleted"].truthy()};
        if (items.empty() || g.groups.back().device != x.device || g.groups.back().folder != x.folder || g.groups.back().launcher != x.launcher || g.groups.back().end - x.when > 180) {
            flush();
            g.groups.push_back({x.launcher, x.folder, x.device, "", x.when, x.when, 0, 0});
        }
        Group& q = g.groups.back();
        q.end = x.when;
        ++(x.deleted ? q.deletions : q.updates);
        items.push_back(x);
    }
    flush();
    g.activity.clear();
    for (const auto& [name, v] : j["activity"]["series"].obj)
        for (const auto& n : v.arr) g.activity[name].push_back(n.num);
    // Fewer folders or changes than before: keep the selection inside the list.
    g.sel = std::clamp(g.sel, 0, std::max(0, static_cast<int>(g.folders.size()) - 1));
    g.have = true;
    want_files_locked();
}

std::string url_part(const std::string& s) {
    std::string o;
    char b[4];
    for (const unsigned char c : s) {
        if (std::isalnum(c) || c == '-' || c == '_' || c == '.') o += static_cast<char>(c);
        else { std::snprintf(b, sizeof b, "%%%02X", c); o += b; }
    }
    return o;
}

void fetch_files(Net& net, const Folder& f) {
    std::string body, used;
    const DWORD st = net.get_any("/api/v1/browse?launcher=" + url_part(f.launcher) + "&folder=" + url_part(f.id), body, used);
    Json j;
    std::string err;
    if (st != 200) err = explain(st);
    else if (!Parser(body).parse(j)) err = "The server sent something this mod can't read.";
    std::vector<File> files;
    for (const auto& x : j.arr) files.push_back({x["path"].str, x["device"].str, x["size"].num, x["updated"].num});
    std::stable_sort(files.begin(), files.end(), [](const File& a, const File& b) { return a.updated > b.updated; });
    std::lock_guard lk(g.m);
    if (g.wanted_key != f.launcher + "/" + f.id) return; // the player moved on
    g.files_error = err;
    if (err.empty()) { g.files = std::move(files); g.files_loaded = true; g.loaded_key = g.wanted_key; g.file_sel = std::clamp(g.file_sel, 0, std::max(0, static_cast<int>(g.files.size()) - 1)); if (g.files.empty()) g.pane = 0; }
}

void net_loop() {
    Net net;
    net.session = WinHttpOpen(L"relaygrid-pause/1.0", WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0);
    for (;;) {
        bool in_folder = false;
        Folder folder;
        {
            std::unique_lock lk(g.m);
            // Idle until the page is open; then refresh every 5 s, or at once when something was opened.
            g.cv.wait(lk, [] { return g.stop || g.visible; });
            if (!g.refresh) g.cv.wait_for(lk, std::chrono::seconds(5), [] { return g.stop || g.refresh; });
            if (g.stop) break;
            if (!g.visible) continue;
            g.refresh = false;
            for (const auto& f : g.folders)
                if (g.tab == 1 && f.launcher + "/" + f.id == g.wanted_key) { folder = f; in_folder = true; }
        }
        try {
            if (!net.session || !net.load_config()) {
                std::lock_guard lk(g.m);
                g.error = "RelayGrid isn't set up on this PC (no config.json in %LOCALAPPDATA%\\RelayGrid).";
                continue;
            }
            if (in_folder) fetch_files(net, folder);
            fetch_overview(net);
        } catch (...) {
            std::lock_guard lk(g.m);
            g.error = "Something went wrong reading the server's answer.";
        }
    }
    if (net.session) WinHttpCloseHandle(net.session);
}

// ---------------------------------------------------------------- drawing
// Everything is laid out in units of 1/1080 of the screen height, so it looks the same at any resolution.
struct Col { float r, g, b, a; };
constexpr Col rgb(int hex, float a = 1.f) { return {(hex >> 16 & 255) / 255.f, (hex >> 8 & 255) / 255.f, (hex & 255) / 255.f, a}; }
constexpr Col fade(Col c, float a) { return {c.r, c.g, c.b, c.a * a}; }
constexpr Col BG0 = rgb(0x241539, .985f), BG1 = rgb(0x0d0b17, .985f), CARD = rgb(0x1d1930), RAISED = rgb(0x2b2546), LINE = rgb(0x3a3456),
              TEXT = rgb(0xf9f9f9), MUTED = rgb(0xaaa4c4), PINK = rgb(0xff74be), PEACH = rgb(0xffb27a), INK = rgb(0x14121f),
              GOOD = rgb(0x5eead4), WARN = rgb(0xfbbf24), BAD = rgb(0xfb7185);
constexpr Col SERIES[] = {rgb(0x338ced), rgb(0xe76624)}; // one per machine; checked for colour blindness on CARD
#define DOT " \xC2\xB7 "
constexpr int REG = VISE_TEXT_WEIGHT_REGULAR, SEMI = VISE_TEXT_WEIGHT_SEMIBOLD, BOLD = VISE_TEXT_WEIGHT_BOLD;
constexpr int LEFT = VISE_TEXT_ALIGN_LEFT, RIGHT = VISE_TEXT_ALIGN_RIGHT, CENTER = VISE_TEXT_ALIGN_CENTER;

std::string size_text(double b) {
    char s[32];
    const char* u[] = {"B", "KB", "MB", "GB", "TB"};
    int i = 0;
    while (b >= 1024 && i < 4) { b /= 1024; ++i; }
    std::snprintf(s, sizeof s, i == 0 || b >= 100 ? "%.0f %s" : "%.1f %s", b, u[i]);
    return s;
}
std::string count_text(double n) {
    std::string s = std::to_string(static_cast<long long>(n));
    for (int i = static_cast<int>(s.size()) - 3; i > 0; i -= 3) s.insert(i, ",");
    return s;
}
std::string ago(double now, double then) {
    if (then <= 0) return "never";
    const double d = std::max(0.0, now - then);
    char s[32];
    if (d < 60) return "just now";
    if (d < 3600) std::snprintf(s, sizeof s, "%.0f min ago", std::floor(d / 60));
    else if (d < 86400) std::snprintf(s, sizeof s, "%.0f h ago", std::floor(d / 3600));
    else std::snprintf(s, sizeof s, "%.0f d ago", std::floor(d / 86400));
    return s;
}
std::string base_name(const std::string& p) { const auto i = p.find_last_of('/'); return i == std::string::npos ? p : p.substr(i + 1); }

struct Pen {
    const vise_draw_api_v1* d;
    float k;        // pixels per unit
    float a = 1.f;  // everything drawn is faded by this
    float dy = 0.f; // and moved down by this
    void rect(float x, float y, float w, float h, Col c, float round = 0) const { d->draw_rect(d->ctx, x * k, (y + dy) * k, w * k, h * k, c.r, c.g, c.b, c.a * a, round * k); }
    void line(float x1, float y1, float x2, float y2, Col c, float t) const { d->draw_line(d->ctx, x1 * k, (y1 + dy) * k, x2 * k, (y2 + dy) * k, c.r, c.g, c.b, c.a * a, t * k); }
    void gradient(float x, float y, float w, float h, Col from, Col to) const { // top to bottom
        if (d->size >= offsetof(vise_draw_api_v1, draw_rect_gradient) + sizeof(void*) && d->draw_rect_gradient)
            d->draw_rect_gradient(d->ctx, x * k, (y + dy) * k, w * k, h * k, from.r, from.g, from.b, from.a * a, to.r, to.g, to.b, to.a * a, VISE_GRADIENT_VERTICAL);
        else rect(x, y, w, h, to);
    }
    float width(const std::string& s, float px, int wt) const {
        float w = 0, h = 0;
        d->measure_text_px(d->ctx, vise::view(s), px * k, wt, &w, &h);
        return w / k;
    }
    void text(float x, float y, const std::string& s, float px, Col c, int wt = REG, int al = LEFT) const {
        d->draw_text_px(d->ctx, x * k, (y + dy) * k, vise::view(s), px * k, wt, c.r, c.g, c.b, c.a * a, al);
    }
    std::string fit(std::string s, float px, int wt, float room) const {
        if (width(s, px, wt) <= room) return s;
        const auto cont = [](char c) { return (static_cast<unsigned char>(c) & 0xC0) == 0x80; };
        while (!s.empty()) {
            while (s.size() > 1 && cont(s.back())) s.pop_back();
            s.pop_back();
            const std::string t = s + "\xE2\x80\xA6";
            if (width(t, px, wt) <= room) return t;
        }
        return s;
    }
};

bool over(float x, float y, float w, float h) { return g.mouse_on && g.mx >= x && g.mx < x + w && g.my >= y && g.my < y + h; }
void hit(float x, float y, float w, float h, Hit::Kind kind, int index = 0) { g.hits.push_back({x, y, w, h, kind, index}); }
float ease(float t) { t = std::clamp(t, 0.f, 1.f); return 1 - (1 - t) * (1 - t) * (1 - t); }
void glide(float& at, float to, float dt) { at = at < 0 || std::fabs(at - to) < .5f ? to : at + (to - at) * std::min(1.f, dt * 22); }

int machine_slot(const std::string& name) { // a machine keeps its colour, whatever order the server lists them in
    int i = 0;
    for (const auto& s : g.activity) { if (s.first == name) return i; ++i; }
    return -1;
}
void machine_dot(const Pen& p, float x, float y, const std::string& name) {
    const int s = machine_slot(name);
    p.rect(x, y, 10, 10, s >= 0 && s < 2 ? SERIES[s] : MUTED, 5);
}

void scrollbar(const Pen& p, float x, float y, float h, int scroll, int fit, int total, Hit::Kind kind) {
    if (total <= fit) return;
    const float th = std::max(36.f, h * fit / total), ty = y + (h - th) * scroll / (total - fit);
    const bool hot = over(x - 10, y, 26, h);
    p.rect(x, y, 6, h, fade(LINE, .5f), 3);
    p.rect(x, ty, 6, th, hot ? PINK : MUTED, 3);
    hit(x - 10, y, 26, h, kind);
}

void circle(const Pen& p, float cx, float cy, float r, Col c) { p.rect(cx - r, cy - r, r * 2, r * 2, c, r); }
Col mix(Col a, Col b, float t) { return {a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t, a.a + (b.a - a.a) * t}; }

// A sun with slits that widen towards the bottom, drawn line by line so it can fade from peach to pink.
void draw_sun(const Pen& p, float cx, float cy, float r, float alpha) {
    const float step = 1 / p.k, top = std::round((cy - r + p.dy) * p.k) / p.k - p.dy; // whole pixels, so strips never overlap
    for (float y = top; y < cy + r; y += step) {
        const float m = y + step / 2 - cy, v = (m + r) / (2 * r);
        if (v < 0 || v > 1 || (v > .56f && std::fmod((v - .56f) * 7.f, 1.f) < .2f + v * .28f)) continue;
        const float half = std::sqrt(std::max(0.f, r * r - m * m));
        p.rect(cx - half, y, half * 2, step, fade(mix(PEACH, PINK, std::min(1.f, v * 1.3f)), alpha));
    }
}

void draw_sky(const Pen& p, float W, ULONGLONG t) {
    p.gradient(0, 0, W, 1080, BG0, BG1);
    const float cx = W - 330, cy = 90;
    for (int i = 9; i > 0; --i) circle(p, cx, cy, 190 + i * 34.f, fade(PINK, .013f));
    draw_sun(p, cx, cy, 190, .34f);
    unsigned seed = 7; // the same stars every time
    const auto rnd = [&] { seed = seed * 1103515245u + 12345u; return (seed >> 16 & 0x7fff) / 32767.f; };
    for (int i = 0; i < 110; ++i) {
        const float x = rnd() * W, y = rnd() * rnd() * 1080, s = 1.4f + rnd() * 2, w = .4f + rnd(), ph = rnd() * 7;
        p.rect(x, y, s, s, fade(TEXT, .22f + .2f * std::sin(static_cast<float>(t % 600000) / 1000.f * w + ph)), s / 2);
    }
}

// Numbers roll up when the page opens.
double rolled(double v, float k) { return v * k; }

void draw_group(const Pen& p, const Group& c, float x, float y, float w, double now) {
    const std::string when = ago(now, c.when);
    std::string head = c.folder.empty() ? c.launcher : c.folder;
    head += ": ";
    if (c.updates) head += count_text(c.updates) + (c.updates == 1 ? " update" : " updates");
    if (c.updates && c.deletions) head += ", ";
    if (c.deletions) head += count_text(c.deletions) + (c.deletions == 1 ? " deletion" : " deletions");
    machine_dot(p, x, y + 9, c.device);
    p.text(x + w, y, when, 18, MUTED, REG, RIGHT);
    p.text(x + 26, y - 1, p.fit(head, 20, SEMI, w - 46 - p.width(when, 18, REG)), 20, TEXT, SEMI);
    p.text(x + 26, y + 26, p.fit(c.device + DOT + c.names, 17, REG, w - 26), 17, MUTED);
}

void draw_machine(const Pen& p, float cx, float cy, const Device& d, bool playing, ULONGLONG t) {
    const int slot = machine_slot(d.name);
    const Col c = fade(slot >= 0 && slot < 2 ? SERIES[slot] : MUTED, d.online ? 1.f : .5f);
    if (playing) {
        const float beat = (t % 1600) / 1600.f;
        circle(p, cx, cy, 38 + beat * 26, fade(PINK, .28f * (1 - beat)));
    }
    circle(p, cx, cy, 38, playing ? PINK : c);
    circle(p, cx, cy, 35, RAISED);
    std::string low = d.name;
    for (char& q : low) q = static_cast<char>(std::tolower(static_cast<unsigned char>(q)));
    if (low.find("laptop") != std::string::npos) {
        p.rect(cx - 13, cy - 12, 26, 18, c, 3); p.rect(cx - 10, cy - 9, 20, 12, RAISED, 1); p.rect(cx - 18, cy + 8, 36, 4, c, 2);
    } else {
        p.rect(cx - 17, cy - 14, 34, 22, c, 3); p.rect(cx - 14, cy - 11, 28, 16, RAISED, 1); p.rect(cx - 2, cy + 8, 4, 6, c); p.rect(cx - 9, cy + 13, 18, 3, c, 1);
    }
    p.text(cx, cy + 48, p.fit(d.name, 20, SEMI, 190), 20, TEXT, SEMI, CENTER);
    p.text(cx, cy + 75, playing ? "Playing" : d.online ? "Online" : "Offline", 17, playing ? PINK : d.online ? GOOD : MUTED, REG, CENTER);
}

// The machines around the server, with pulses along the lines that are in use.
void draw_map(const Pen& p, float x, float y, float w, float h, ULONGLONG t) {
    const float cx = x + w / 2, cy = y + h / 2 - 22;
    const int n = std::min(4, static_cast<int>(g.devices.size())), left = (n + 1) / 2;
    struct Spot { float x, y; };
    Spot at[4]{};
    for (int i = 0; i < n; ++i) {
        const bool l = i < left;
        const int side = l ? left : n - left, k = l ? i : i - left;
        at[i] = {l ? x + 110 : x + w - 110, side == 1 ? cy : cy + (k ? 62.f : -62.f)};
        const auto& d = g.devices[i];
        const bool playing = g.lock_held && g.lock_device == d.name;
        const float mx = (at[i].x + cx) / 2, my = (at[i].y + cy) / 2 + ((i % 2 == 0) == l ? -46.f : 46.f);
        const auto curve = [&](float q) { const float o = 1 - q; return Spot{o * o * at[i].x + 2 * o * q * mx + q * q * cx, o * o * at[i].y + 2 * o * q * my + q * q * cy}; };
        for (int s = 0; s < 64; ++s) {
            if (!d.online && s % 3) continue;
            const Spot q = curve(s / 64.f), r = curve((s + 1) / 64.f);
            p.line(q.x, q.y, r.x, r.y, fade(rgb(0x5b5287), d.online ? 1.f : .6f), 2);
        }
        if (!d.online) continue;
        const int slot = machine_slot(d.name);
        const Col c = playing ? PINK : slot >= 0 && slot < 2 ? SERIES[slot] : MUTED;
        const ULONGLONG lap = playing ? 1700 : 3800;
        for (int s = 0; s < 3; ++s) {
            float q = std::fmod((t % lap) / static_cast<float>(lap) + s / 3.f, 1.f);
            if (s == 1) q = 1 - q; // changes travel both ways
            for (int tail = 5; tail >= 0; --tail) {
                const float b = q + (s == 1 ? .012f : -.012f) * tail;
                if (b < 0 || b > 1) continue;
                const Spot o = curve(b);
                circle(p, o.x, o.y, 5.f - tail * .6f, fade(c, 1.f - tail * .17f));
            }
        }
    }
    circle(p, cx, cy, 72, CARD);
    for (int i = 0; i < 28; ++i) {
        const float a = i / 28.f * 6.28318f + (t % 60000) / 60000.f * 6.28318f;
        circle(p, cx + std::cos(a) * 68, cy + std::sin(a) * 68, 1.7f, rgb(0x6a609a));
    }
    draw_sun(p, cx, cy, 52, 1);
    p.text(cx, cy + 80, p.fit(g.name, 21, SEMI, 220), 21, TEXT, SEMI, CENTER);
    p.text(cx, cy + 108, "Revision " + count_text(g.rev), 17, MUTED, REG, CENTER);
    for (int i = 0; i < n; ++i) draw_machine(p, at[i].x, at[i].y, g.devices[i], g.lock_held && g.lock_device == g.devices[i].name, t);
}

void draw_overview(const Pen& p, float x, float y, float w, float h, double now, float grow, ULONGLONG t) {
    const float gap = 20, lw = (w - gap) * .6f, rx = x + lw + gap, rw = w - lw - gap;
    double files = 0;
    const Folder* last = nullptr;
    for (const auto& f : g.folders) { files += f.files; if (!last || f.updated > last->updated) last = &f; }

    const float ah = 390, say = w * .4f;
    p.rect(x, y, w, ah, CARD, 20);
    std::string head = "Everything is in sync", sub = last && last->updated > 0 ? "Last change " + ago(now, last->updated) + ", in " + last->name + " from " + last->device : "Nothing has synced yet";
    int behind = 0;
    for (const auto& d : g.devices) if (d.online && !d.status.starts_with("in sync")) ++behind;
    if (!g.error.empty()) { head = g.name + " is offline"; sub = "Showing what it sent last"; }
    else if (g.lock_held) { head = "Playing on " + g.lock_device; sub = "Saves upload as the game writes them"; }
    else if (behind) { head = "Catching up"; sub = "Some changes still have to sync"; }
    p.text(x + 36, y + 90, p.fit(head, 48, BOLD, say - 40), 48, TEXT, BOLD);
    p.text(x + 36, y + 158, p.fit(sub, 21, REG, say - 40), 21, MUTED);
    draw_map(p, x + say, y, w - say, 288, t);
    const std::pair<const char*, std::string> stats[] = {{"Files synced", count_text(rolled(files, grow))}, {"Versions in history", count_text(rolled(g.versions, grow))},
                                                         {"Stored, with history", size_text(rolled(g.stored_bytes, grow))}, {"Free on the server", size_text(rolled(g.free_bytes, grow))}};
    p.rect(x, y + 288, w, 1, LINE);
    for (int i = 0; i < 4; ++i) {
        const float sx = x + 36 + (w - 72) * i / 4;
        p.text(sx, y + 304, stats[i].second, 34, TEXT, BOLD);
        p.text(sx, y + 348, stats[i].first, 18, MUTED);
    }

    // activity: one strip per machine, each with its own peak written beside it
    const float cy = y + ah + gap, ch = h - ah - gap;
    p.rect(x, cy, lw, ch, CARD, 20);
    p.text(x + 32, cy + 22, "File changes, last 48 hours", 24, TEXT, BOLD);
    const int n = std::min(2, static_cast<int>(g.activity.size()));
    const float top = cy + 70, foot = cy + ch - 46, sh = n ? (foot - top) / n : 0;
    int slot = 0;
    for (const auto& [name, v] : g.activity) {
        if (slot >= n) break;
        const float sy = top + sh * slot, base = sy + sh - 14, bh = base - sy - 38;
        double peak = 0, sum = 0;
        for (double q : v) { peak = std::max(peak, q); sum += q; }
        machine_dot(p, x + 32, sy + 8, name);
        p.text(x + 52, sy, name, 19, TEXT, SEMI);
        p.text(x + lw - 32, sy, count_text(sum) + " changes, busiest hour " + count_text(peak), 18, MUTED, REG, RIGHT);
        const float bw = (lw - 64) / std::max<std::size_t>(1, v.size());
        p.rect(x + 32, base, lw - 64, 1, LINE);
        for (std::size_t i = 0; i < v.size() && peak > 0; ++i) {
            if (v[i] <= 0) continue;
            const float q = std::max(4.f, static_cast<float>(bh * v[i] / peak)) * grow, bx = x + 32 + bw * i;
            p.rect(bx + 1, base - q, std::max(2.f, bw - 2), q, SERIES[slot], std::min(4.f, q / 2));
            if (over(bx, sy + 30, bw, base - sy - 30)) {
                const std::string s = count_text(v[i]) + " in this hour";
                const float tw = p.width(s, 17, SEMI) + 24, tx = std::min(bx + bw + 6, x + lw - 32 - tw);
                p.rect(tx, sy + 34, tw, 32, INK, 8);
                p.text(tx + 12, sy + 39, s, 17, TEXT, SEMI);
            }
        }
        ++slot;
    }
    p.text(x + 32, foot + 6, "48 h ago", 17, MUTED);
    p.text(x + lw / 2, foot + 6, "24 h ago", 17, MUTED, REG, CENTER);
    p.text(x + lw - 32, foot + 6, "now", 17, MUTED, REG, RIGHT);

    p.rect(rx, cy, rw, ch, CARD, 20);
    p.text(rx + 28, cy + 22, "Latest changes", 24, TEXT, BOLD);
    const int fitn = std::max(0, static_cast<int>((ch - 80) / 72));
    for (int i = 0; i < std::min(fitn, static_cast<int>(g.groups.size())); ++i) draw_group(p, g.groups[i], rx + 28, cy + 74 + 72.f * i, rw - 56, now);
}

void draw_storage(const Pen& p, float x, float y, float w, float h, float grow) {
    const float gap = 20, lw = (w - gap) * .62f, rx = x + lw + gap, rw = w - lw - gap;
    p.rect(x, y, lw, h, CARD, 20);
    p.text(x + 32, y + 24, "Space by folder", 24, TEXT, BOLD);
    std::vector<const Folder*> by;
    for (const auto& f : g.folders) by.push_back(&f);
    std::sort(by.begin(), by.end(), [](const Folder* a, const Folder* b) { return a->size > b->size; });
    const int n = std::min(static_cast<int>(by.size()), static_cast<int>((h - 90) / 62));
    for (int i = 0; i < n; ++i) {
        const float ry = y + 84 + 62.f * i, bx = x + 300, room = lw - 300 - 150;
        p.text(x + 32, ry, p.fit(by[i]->name, 21, SEMI, 255), 21, TEXT, SEMI);
        p.text(x + lw - 32, ry, size_text(by[i]->size), 20, TEXT, REG, RIGHT);
        const float full = by[0]->size > 0 ? static_cast<float>(room * by[i]->size / by[0]->size) : 0;
        p.rect(bx, ry + 6, std::max(3.f, full * grow), 16, SERIES[0], std::min(4.f, std::max(3.f, full * grow) / 2));
    }
    p.rect(rx, y, rw, 330, CARD, 20);
    p.text(rx + 32, y + 24, "Server disk", 24, TEXT, BOLD);
    p.text(rx + 32, y + 74, size_text(rolled(g.free_bytes, grow)) + " free", 46, TEXT, BOLD);
    const double used = std::max(0.0, g.disk_total - g.free_bytes);
    const float part = g.disk_total > 0 ? static_cast<float>(used / g.disk_total) : 0;
    p.rect(rx + 32, y + 152, rw - 64, 16, RAISED, 8);
    p.rect(rx + 32, y + 152, std::max(16.f, (rw - 64) * part * grow), 16, part > .9f ? BAD : part > .75f ? WARN : SERIES[0], 8);
    p.text(rx + 32, y + 186, p.fit(count_text(std::round(part * 100)) + "% of " + size_text(g.disk_total) + " is used by everything on " + g.name, 19, REG, rw - 64), 19, MUTED);
    p.rect(rx + 32, y + 232, rw - 64, 1, LINE);
    p.text(rx + 32, y + 252, size_text(g.stored_bytes), 28, TEXT, BOLD);
    p.text(rx + 32, y + 288, p.fit("Sync files, including " + count_text(g.versions) + " versions of history", 18, REG, rw - 64), 18, MUTED);
}

void draw_files(const Pen& p, float x, float y, float w, float h, double now, float dt) {
    static float folder_y = -1, file_y = -1;
    const float gap = 20, lw = std::min(520.f, w * .36f), rx = x + lw + gap, rw = w - lw - gap;
    constexpr float FR = 76, RR = 58;

    p.rect(x, y, lw, h, CARD, 20);
    g.folders_fit = std::max(1, static_cast<int>((h - 24) / FR));
    g.scroll = std::clamp(g.scroll, 0, std::max(0, static_cast<int>(g.folders.size()) - g.folders_fit));
    if (!g.folders.empty() && g.sel >= g.scroll && g.sel < g.scroll + g.folders_fit) {
        glide(folder_y, y + 12 + FR * (g.sel - g.scroll), dt);
        p.rect(x + 12, folder_y, lw - 36, FR - 4, g.pane == 0 ? PINK : RAISED, 12);
    }
    for (int i = 0; i < g.folders_fit && g.scroll + i < static_cast<int>(g.folders.size()); ++i) {
        const int n = g.scroll + i;
        const auto& f = g.folders[n];
        const float ry = y + 12 + FR * i;
        const bool on = n == g.sel && g.pane == 0;
        if (n != g.sel && over(x + 12, ry, lw - 36, FR - 4)) p.rect(x + 12, ry, lw - 36, FR - 4, fade(RAISED, .6f), 12);
        const std::string sz = size_text(f.size);
        p.text(x + 32, ry + 11, p.fit(f.name, 22, SEMI, lw - 100 - p.width(sz, 18, SEMI)), 22, on ? INK : TEXT, SEMI);
        p.text(x + 32, ry + 40, p.fit(f.launcher_name + DOT + count_text(f.files) + (f.files == 1 ? " file" : " files"), 17, REG, lw - 80), 17, on ? INK : MUTED);
        p.text(x + lw - 44, ry + 13, sz, 18, on ? INK : MUTED, SEMI, RIGHT);
        hit(x + 12, ry, lw - 36, FR - 4, Hit::FOLDER, n);
    }
    scrollbar(p, x + lw - 14, y + 16, h - 32, g.scroll, g.folders_fit, static_cast<int>(g.folders.size()), Hit::FOLDER_BAR);

    p.rect(rx, y, rw, h, CARD, 20);
    if (g.folders.empty()) return;
    const auto& f = g.folders[std::clamp(g.sel, 0, static_cast<int>(g.folders.size()) - 1)];
    p.text(rx + 28, y + 20, p.fit(f.name, 30, BOLD, rw * .5f), 30, TEXT, BOLD);
    p.text(rx + rw - 28, y + 30, p.fit("Changed " + ago(now, f.updated) + (f.device.empty() ? "" : " by " + f.device), 18, REG, rw * .45f), 18, MUTED, REG, RIGHT);
    const float hy = y + 78, ly = hy + 34, c_when = rx + rw - 40, c_dev = c_when - 150, c_size = c_dev - 150;
    p.text(rx + 28, hy, "Name", 17, MUTED);
    p.text(c_size, hy, "Size", 17, MUTED, REG, RIGHT);
    p.text(c_dev, hy, "Machine", 17, MUTED, REG, RIGHT);
    p.text(c_when, hy, "Changed", 17, MUTED, REG, RIGHT);
    p.rect(rx + 28, ly - 6, rw - 56, 1, LINE);
    g.files_fit = std::max(1, static_cast<int>((y + h - 12 - ly) / RR));
    const bool ready = g.files_loaded && g.loaded_key == f.launcher + "/" + f.id;
    if (!ready || g.files.empty()) {
        p.text(rx + rw / 2, y + h / 2, !g.files_error.empty() ? p.fit(g.files_error, 20, REG, rw - 60) : ready ? "This folder is empty" : "Loading files\xE2\x80\xA6", 20, MUTED, REG, CENTER);
        return;
    }
    g.file_scroll = std::clamp(g.file_scroll, 0, std::max(0, static_cast<int>(g.files.size()) - g.files_fit));
    if (g.pane == 1 && g.file_sel >= g.file_scroll && g.file_sel < g.file_scroll + g.files_fit) {
        glide(file_y, ly + RR * (g.file_sel - g.file_scroll), dt);
        p.rect(rx + 14, file_y, rw - 40, RR - 4, PINK, 10);
    } else file_y = -1;
    for (int i = 0; i < g.files_fit && g.file_scroll + i < static_cast<int>(g.files.size()); ++i) {
        const int n = g.file_scroll + i;
        const auto& q = g.files[n];
        const float ry = ly + RR * i;
        const bool on = g.pane == 1 && n == g.file_sel;
        if (!on && over(rx + 14, ry, rw - 40, RR - 4)) p.rect(rx + 14, ry, rw - 40, RR - 4, fade(RAISED, .6f), 10);
        const Col sub = on ? INK : MUTED;
        const float room = c_size - 100 - (rx + 28);
        const auto cut = q.path.find_last_of('/');
        const std::string dir = cut == std::string::npos ? "" : q.path.substr(0, cut);
        p.text(rx + 28, ry + (dir.empty() ? 15 : 6), p.fit(base_name(q.path), 19, SEMI, room), 19, on ? INK : TEXT, SEMI);
        if (!dir.empty()) p.text(rx + 28, ry + 30, p.fit(dir, 15, REG, room), 15, sub);
        p.text(c_size, ry + 15, size_text(q.size), 18, sub, REG, RIGHT);
        p.text(c_dev, ry + 15, p.fit(q.device, 18, REG, 135), 18, sub, REG, RIGHT);
        p.text(c_when, ry + 15, ago(now, q.updated), 18, sub, REG, RIGHT);
        hit(rx + 14, ry, rw - 40, RR - 4, Hit::FILE, n);
    }
    scrollbar(p, rx + rw - 16, ly, y + h - 16 - ly, g.file_scroll, g.files_fit, static_cast<int>(g.files.size()), Hit::FILE_BAR);
}

void draw_activity(const Pen& p, float x, float y, float w, float h, double now) {
    p.rect(x, y, w, h, CARD, 20);
    if (g.groups.empty()) { p.text(x + w / 2, y + h / 2, "No changes yet", 20, MUTED, REG, CENTER); return; }
    constexpr float RR = 70;
    g.changes_fit = std::max(1, static_cast<int>((h - 40) / RR));
    g.change_scroll = std::clamp(g.change_scroll, 0, std::max(0, static_cast<int>(g.groups.size()) - g.changes_fit));
    for (int i = 0; i < g.changes_fit && g.change_scroll + i < static_cast<int>(g.groups.size()); ++i) {
        const float ry = y + 24 + RR * i;
        if (i) p.rect(x + 32, ry - 6, w - 80, 1, fade(LINE, .6f));
        draw_group(p, g.groups[g.change_scroll + i], x + 32, ry + 4, w - 88, now);
    }
    scrollbar(p, x + w - 20, y + 20, h - 40, g.change_scroll, g.changes_fit, static_cast<int>(g.groups.size()), Hit::CHANGE_BAR);
}

void draw_page(const vise_draw_api_v1* d) {
    static ULONGLONG last = 0;
    const ULONGLONG t = GetTickCount64();
    const float dt = std::min(.1f, (t - last) / 1000.f);
    last = t;
    Pen p{d, d->viewport_height / 1080.f};
    const float W = d->viewport_width / p.k, w = std::min(1720.f, W - 160), x = (W - w) / 2;
    const float in = ease((t - g.opened) / 220.f);
    const double now = g.server_now + (t - g.got_at) / 1000.0;
    g.unit_w = W;
    g.hits.clear();

    p.a = in;
    draw_sky(p, W, t);
    p.dy = (1 - in) * 18;

    // header: a setting sun, the name, the tabs, the state
    draw_sun(p, x + 26, 74, 26, 1);
    p.text(x + 70, 47, "RelayGrid", 40, TEXT, BOLD);
    const char* names[] = {"Overview", "Files", "Activity", "Storage"};
    const float tw = 150, tx = x + w / 2 - tw * 2;
    static float pill = -1;
    glide(pill, tw * g.tab, dt);
    p.rect(tx - 6, 46, tw * 4 + 12, 56, RAISED, 28);
    p.rect(tx + pill, 52, tw, 44, PINK, 22);
    for (int i = 0; i < 4; ++i) {
        p.text(tx + tw * (i + .5f), 61, names[i], 21, i == g.tab ? INK : over(tx + tw * i, 46, tw, 56) ? TEXT : MUTED, SEMI, CENTER);
        hit(tx + tw * i, 46, tw, 56, Hit::TAB, i);
    }
    const bool up = g.have && g.error.empty();
    const std::string state = up ? "Online" : !g.error.empty() ? "Offline" : "Connecting\xE2\x80\xA6";
    const Col sc = up ? GOOD : !g.error.empty() ? BAD : WARN;
    p.text(x + w - 70, 60, state, 21, TEXT, SEMI, RIGHT);
    p.rect(x + w - 70 - p.width(state, 21, SEMI) - 24, 69, 12, 12, sc, 6);
    const bool hot = over(x + w - 48, 50, 48, 48);
    p.rect(x + w - 48, 50, 48, 48, hot ? PINK : RAISED, 24);
    p.text(x + w - 24, 58, "\xC3\x97", 28, hot ? INK : TEXT, SEMI, CENTER);
    hit(x + w - 48, 50, 48, 48, Hit::CLOSE);

    float y = 136;
    if (!g.error.empty()) {
        p.rect(x, y, w, 52, fade(BAD, .16f), 12);
        p.text(x + 22, y + 14, p.fit(g.error + (g.have ? " Showing what it last sent." : ""), 20, SEMI, w - 44), 20, BAD, SEMI);
        y += 68;
    }
    const float h = 996 - y;
    Pen body = p;
    const float swap = ease((t - g.tab_at) / 160.f);
    body.a *= swap;
    body.dy += (1 - swap) * 10;
    static ULONGLONG since = 0, page = 0; // when the numbers first showed on this visit
    if (page != g.opened) { page = g.opened; since = 0; }
    if (g.have && !since) since = t;
    const float grow = ease((t - std::max(since, g.tab_at)) / 700.f);
    if (!g.have) { if (g.error.empty()) p.text(W / 2, 520, "Connecting\xE2\x80\xA6", 26, MUTED, REG, CENTER); }
    else if (g.tab == 0) draw_overview(body, x, y, w, h, now, grow, t);
    else if (g.tab == 1) draw_files(body, x, y, w, h, now, dt);
    else if (g.tab == 2) draw_activity(body, x, y, w, h, now);
    else draw_storage(body, x, y, w, h, grow);

    // footer
    float fx = x;
    const auto hint = [&](const char* key, const char* what) {
        const float kw = p.width(key, 17, SEMI) + 20;
        p.rect(fx, 1016, kw, 30, RAISED, 8);
        p.text(fx + 10, 1020, key, 17, TEXT, SEMI);
        p.text(fx + kw + 10, 1020, what, 17, MUTED);
        fx += kw + 10 + p.width(what, 17, REG) + 32;
    };
    if (g.pad) {
        hint("LB / RB", "Switch tab");
        if (g.tab == 1 || g.tab == 2) hint("D-pad", "Move");
        if (g.tab == 1) hint("A", "Open folder");
        hint("B", g.tab == 1 && g.pane == 1 ? "Back to folders" : "Back to the game menu");
    } else {
        hint("Q / E", "Switch tab");
        if (g.tab == 1 || g.tab == 2) hint("Arrows", "Move");
        if (g.tab == 1) hint("Enter", "Open folder");
        hint("Esc", g.tab == 1 && g.pane == 1 ? "Back to folders" : "Back to the game menu");
    }

    if (g.mouse_on && !g.os_cursor) { // the game hides the Windows pointer, so show where it is
        p.dy = 0;
        p.rect(g.mx - 9, g.my - 9, 18, 18, INK, 9);
        p.rect(g.mx - 6, g.my - 6, 12, 12, PINK, 6);
    }
}

void VISE_CALL on_hud(void*, const vise_draw_api_v1* d) {
    if (!d || d->size < offsetof(vise_draw_api_v1, measure_text_px) + sizeof(void*) || d->viewport_height < 1) return;
    try {
        std::lock_guard lk(g.m);
        if (g.visible) draw_page(d);
    } catch (...) {
    }
}

// ---------------------------------------------------------------- the game's pause menu
// VISE 0.9.5 adds the row, but forgets which row has focus after a mouse click or a submenu, and then lets the
// press run the action of the stock row it was copied from. So the row is watched here as well: focus_detour
// knows it by its label, and match_detour takes the press. Offsets are the ones VISE verified for build 1.0.2.1.
constexpr char ROW_LABEL[] = "RelayGrid";
constexpr uint64_t FOCUS_FN = 0x591190, LAUNCH_FN = 0x40320C0, MATCH_FN = 0x22BF150, IS_PANEL_FN = 0x593240, TEXT_FN = 0x37580D0;
constexpr uint8_t FOCUS_BYTES[] = {0x56, 0x57, 0x55, 0x53, 0x48, 0x83, 0xEC, 0x38, 0x48, 0x8B, 0x02, 0x48, 0x8D, 0x5C, 0x24, 0x34};
constexpr uint8_t LAUNCH_BYTES[] = {0x56, 0x48, 0x83, 0xEC, 0x20, 0x48, 0x89, 0xCE, 0xE8, 0x73, 0x01, 0x00, 0x00, 0x84, 0xC0, 0xB8, 0x9B, 0xA9, 0xF2, 0x72};
constexpr uint8_t MATCH_BYTES[] = {0x48, 0x89, 0xD0, 0x89, 0xCA, 0x4C, 0x89, 0xC1, 0x45, 0x31, 0xC9, 0x49, 0x89, 0xC0};
constexpr uint64_t VT_FOCUS_GAINED = 0x6317300, VT_FOCUS_LOST = 0x6317340, VT_ACCEPT = 0x6318160, VT_ROW = 0x6310470,
                   VT_ICON = 0x619DBA0, VT_TEXT = 0x61A2C90, VT_TEXT2 = 0x61A38E0;
constexpr uint64_t ICON_SET = 0xF12C8D5E71C5119Bull;
constexpr uint32_t VISE_TEXT_FIRST = 0x4C415251, VISE_TEXT_COUNT = 256; // hashes VISE gives its own words
constexpr uint32_t FAILED = 0xFF6220A6;                                // joaat("FAILED"), a refused launch

using FocusFn = void(void* widget, void* message);
using LaunchFn = void(void* op);
using MatchFn = int(uint32_t count, void* bindings, void* event);
FocusFn* focus_original = nullptr;
LaunchFn* launch_original = nullptr;
MatchFn* match_original = nullptr;
std::atomic<const void*> g_row_widget{nullptr}; // our row, while it has focus
std::atomic<int> g_focus_ticks{0};

template <class T> T at(const void* p, std::size_t off) { return *reinterpret_cast<const T*>(static_cast<const uint8_t*>(p) + off); }
bool is(const void* obj, uint64_t vt) { return obj && at<uint64_t>(obj, 0) == g_base + vt; }

bool our_label(uint32_t hash) {
    if (hash - VISE_TEXT_FIRST >= VISE_TEXT_COUNT) return false; // VISE answers these itself; the game never sees them
    const void* e = reinterpret_cast<void* (*)(void*, uint32_t, uint8_t, void*)>(g_base + TEXT_FN)(nullptr, hash, 1, nullptr);
    const char* s = e ? at<const char*>(e, 8) : nullptr;
    return s && std::strcmp(s, ROW_LABEL) == 0;
}

struct RowLook { int icons = 0, nodes = 0; bool ours = false; };
void look(const void* n, int depth, RowLook& r) {
    if (!n || depth > 8 || ++r.nodes > 200) return;
    if (is(n, VT_ICON)) { r.icons += at<uint64_t>(n, 0x188) == ICON_SET; return; }
    if (is(n, VT_TEXT) || is(n, VT_TEXT2)) r.ours = r.ours || our_label(at<uint32_t>(n, 0x198));
    if (!reinterpret_cast<void* (*)(const void*)>(g_base + IS_PANEL_FN)(n)) return;
    const uint32_t count = at<uint32_t>(n, 0x16C);
    const auto kids = at<const void* const*>(n, 0x170);
    if (!kids || count > 64) return;
    for (uint32_t i = 0; i < count; ++i) look(kids[i], depth + 1, r);
}

// The widget's memory is the game's: a wrong guess must not take the game down with it.
enum Focus { NOTHING, GAINED, LOST };
Focus look_guarded(const void* widget, const void* message, RowLook& r) {
    __try {
        if (!is(widget, VT_ROW)) return NOTHING;
        if (is(message, VT_FOCUS_LOST)) return LOST;
        if (!is(message, VT_FOCUS_GAINED)) return NOTHING;
        look(widget, 0, r);
        return GAINED;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return NOTHING;
    }
}
bool is_accept(const void* event) {
    __try { return is(event, VT_ACCEPT); } __except (EXCEPTION_EXECUTE_HANDLER) { return false; }
}

void log_few(const char* s) { // says what happened without filling vise.log
    static std::atomic<int> lines{0};
    if (lines.fetch_add(1) < 60) log(VISE_LOG_INFO, s);
}

void focus_detour(void* widget, void* message) {
    RowLook r;
    const Focus f = look_guarded(widget, message, r);
    if (f == GAINED && r.icons <= 1) { // more than one icon is the whole list, which says nothing about the row
        g_focus_ticks = 0;
        const void* was = g_row_widget.exchange(r.ours ? widget : nullptr);
        if (r.ours && !was) log_few("row focused");
    } else if (f == LOST) {
        const void* me = widget;
        g_row_widget.compare_exchange_strong(me, nullptr);
    }
    focus_original(widget, message);
}

void open_page(const char* how) {
    const ULONGLONG t = GetTickCount64();
    g_ticks_stop_in_menu = t - g_last_tick.load() > 200;
    g_ticks_since_open = 0;
    {
        std::lock_guard lk(g.m);
        if (g.stop || g.visible) return;
        g_page = true;
        g.visible = true;
        g.closing = false;
        g.mouse_on = false;
        g.mouse_from = {LONG_MIN, 0};
        g.tab = g.pane = 0;
        g.opened = t;
        g.refresh = true;
        g.cv.notify_all();
    }
    log_few(how);
}

// An Accept that reaches the game while the page is up. Our own polling acts on the ones it can see; one it
// can't see (a pad without XInput) means Back is invisible as well, so close rather than strand the player.
void accept_on_page() {
    (void)read_input();
    const ULONGLONG t = GetTickCount64();
    std::lock_guard lk(g.m);
    if (g.visible && t - g.opened > 500 && t - g_last_accept.load() > 500) close_locked();
}

void launch_detour(void* op) {
    const bool page = g_page.load();
    if (!page && !g_row_widget.load()) return launch_original(op);
    *reinterpret_cast<uint32_t*>(static_cast<uint8_t*>(op) + 0x18) = FAILED;
    if (!page) open_page("page opened (from the launch of the copied row)");
}

int match_detour(uint32_t count, void* bindings, void* event) {
    const bool page = g_page.load();
    if (!page && !g_row_widget.load()) return match_original(count, bindings, event);
    const bool accept = is_accept(event);
    if (page) { if (accept) accept_on_page(); return 1; } // handled: the menu behind the page must not move
    if (!accept) return match_original(count, bindings, event);
    open_page("page opened (press taken from the menu)");
    return 1;
}

int32_t VISE_CALL on_select(void*, vise_handle_t) {
    if (g_page.load()) accept_on_page();
    else open_page("page opened (press passed on by VISE)");
    return 1;
}

void VISE_CALL on_tick(void*, double) {
    g_last_tick = GetTickCount64();
    // Script ticks stand still while the pause menu is up. If they run again, the menu is gone.
    if (g_focus_ticks.fetch_add(1) > 10) g_row_widget = nullptr;
    if (!g_page.load() || !g_ticks_stop_in_menu.load() || g_ticks_since_open.fetch_add(1) != 5) return;
    std::lock_guard lk(g.m);
    close_locked();
}

void stop_threads() {
    {
        std::lock_guard lk(g.m);
        g.stop = true;
        g.visible = g.closing = false;
        g_page = false;
        g.cv.notify_all();
    }
    if (g.input_thread.joinable()) g.input_thread.join();
    if (g.net_thread.joinable()) g.net_thread.join();
}

} // namespace

VISE_PLUGIN_ENTRY(const vise_host_api_v1* host, vise_plugin_info_v1* info) {
    try {
        const vise::Host api(host);
        if (const auto st = api.check(); st != VISE_OK) return st;
        if (const auto st = vise::fill_info(info, "relaygrid-pause", "3.0.0", "RelayGrid"); st != VISE_OK) return st;
        if (!api.has_capability("hooks") || !api.has_capability("pause_menu") || !api.has_capability("overlay_draw")) return VISE_ERR_NOT_SUPPORTED;
        g.host = api;
        g.stop = false;
        vise_target_image_info_v1 image{};
        image.size = sizeof image;
        if (host->target_image(host->ctx, &image) != VISE_OK || !image.base_address) return VISE_ERR_UNAVAILABLE;
        g_base = image.base_address;

        vise_status_t st = api.register_hud(&on_hud, nullptr, &g.hud);
        if (st == VISE_OK) st = api.register_tick(&on_tick, nullptr, &g.tick);
        if (st == VISE_OK) st = api.register_hook<MatchFn>(MATCH_FN, &match_detour, &match_original, &g.hooks[0], MATCH_BYTES);
        if (st == VISE_OK) st = api.register_hook<FocusFn>(FOCUS_FN, &focus_detour, &focus_original, &g.hooks[1], FOCUS_BYTES);
        if (st == VISE_OK) st = api.register_hook<LaunchFn>(LAUNCH_FN, &launch_detour, &launch_original, &g.hooks[2], LAUNCH_BYTES);
        // The button goes last: it must not exist without the hooks that catch its press.
        if (st == VISE_OK) {
            vise_pause_entry_desc_v1 e{};
            e.size = sizeof e;
            e.label = vise::view(std::string_view(ROW_LABEL));
            e.on_select = &on_select;
            e.icon_kind = VISE_PAUSE_ICON_DEFAULT;
            st = host->register_pause_entry(host->ctx, &e, &g.row);
        }
        if (st != VISE_OK) {
            for (auto& h : g.hooks) if (vise_handle_valid(h)) (void)api.unregister_hook(h);
            if (vise_handle_valid(g.tick)) (void)api.unregister_tick(g.tick);
            if (vise_handle_valid(g.hud)) (void)api.unregister_hud(g.hud);
            log(VISE_LOG_WARN, std::string("not started: ") + vise_status_name(st));
            return st;
        }
        g.input_thread = std::thread(input_loop);
        g.net_thread = std::thread(net_loop);
        log(VISE_LOG_INFO, "ready; 'RelayGrid' button added to the pause menu, the Store is untouched");
        return VISE_OK;
    } catch (...) {
        stop_threads();
        return VISE_ERR_INTERNAL;
    }
}

VISE_PLUGIN_SHUTDOWN(const vise_host_api_v1*) {
    stop_threads();
    if (vise_handle_valid(g.row)) (void)g.host.unregister_pause_entry(g.row);
    for (auto& h : g.hooks) if (vise_handle_valid(h)) (void)g.host.unregister_hook(h);
    if (vise_handle_valid(g.hud)) (void)g.host.unregister_hud(g.hud);
    if (vise_handle_valid(g.tick)) (void)g.host.unregister_tick(g.tick);
    g.row = g.hud = g.tick = {};
}
