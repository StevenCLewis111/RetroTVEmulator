/* A libretro core that draws with OpenGL, for the graphics-card drawing tests (S461).
 * Each frame it clears its picture to blue, paints the picture's top-left 8x8 red and its
 * bottom-right 8x8 green (in OpenGL's bottom-left coordinates), and hands the frame over as
 * RETRO_HW_FRAME_BUFFER_VALID. From frame 3 it draws 400x300 instead of 320x240. Its state is
 * the frame count; it declares one option (gltest_speed); offered DirectX 11 (preferred 7) it asks for it, as Flycast does. gl_test_counts() gives how many times the frontend called context_reset and
 * context_destroy, and whether the framebuffer it was given was not 0.
 * Built by the test suite: gcc -shared -fPIC -o gl_test_core.so gl_test_core.c */
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

typedef void (*fn_t)(void);
typedef bool (*env_t)(unsigned, void *);
typedef void (*video_t)(const void *, unsigned, unsigned, size_t);
typedef uintptr_t (*fb_t)(void);
typedef fn_t (*proc_t)(const char *);

struct hw {
    int context_type; fn_t context_reset; fb_t get_current_framebuffer; proc_t get_proc_address;
    bool depth; bool stencil; bool bottom_left_origin; unsigned version_major; unsigned version_minor;
    bool cache_context; fn_t context_destroy; bool debug_context;
};
struct geometry { unsigned base_width, base_height, max_width, max_height; float aspect_ratio; };
struct timing { double fps, sample_rate; };
struct av_info { struct geometry geometry; struct timing timing; };
struct sys_info { const char *library_name, *library_version, *valid_extensions; bool need_fullpath, block_extract; };

static env_t env; static video_t video; static struct hw hw;
static int resets, destroys, frames, nonzero_fb;
static void (*pClearColor)(float, float, float, float);
static void (*pClear)(unsigned);
static void (*pBindFramebuffer)(unsigned, unsigned);
static void (*pViewport)(int, int, int, int);
static void (*pScissor)(int, int, int, int);
static void (*pEnable)(unsigned);
static void (*pDisable)(unsigned);

static void reset_cb(void) {
    resets++;
    pClearColor = (void *)hw.get_proc_address("glClearColor");
    pClear = (void *)hw.get_proc_address("glClear");
    pBindFramebuffer = (void *)hw.get_proc_address("glBindFramebuffer");
    pViewport = (void *)hw.get_proc_address("glViewport");
    pScissor = (void *)hw.get_proc_address("glScissor");
    pEnable = (void *)hw.get_proc_address("glEnable");
    pDisable = (void *)hw.get_proc_address("glDisable");
}
static void destroy_cb(void) { destroys++; }

void gl_test_counts(int *out) { out[0] = resets; out[1] = destroys; out[2] = frames; out[3] = nonzero_fb; }

struct variable { const char *key; const char *value; };
static const struct variable vars[] = { { "gltest_speed", "Speed; normal|fast|fastest" }, { NULL, NULL } };
void retro_set_environment(env_t cb) { env = cb; env(16, (void *)vars); }
void retro_set_video_refresh(video_t cb) { video = cb; }
void retro_set_audio_sample(void *cb) { (void)cb; }
void retro_set_audio_sample_batch(void *cb) { (void)cb; }
void retro_set_input_poll(void *cb) { (void)cb; }
void retro_set_input_state(void *cb) { (void)cb; }
typedef void (*log_t)(int, const char *, ...);
struct log_cb { log_t log; };
void retro_init(void) {
    struct log_cb cb = { 0 };
    if (env(27, &cb) && cb.log) { cb.log(1, "GL test core %d ready: %s\n", 42, "yes"); cb.log(3, "a test error %u\n", 7u); cb.log(0, "debug line\n"); }
    env(9999, NULL);
}
void retro_deinit(void) {}
unsigned retro_api_version(void) { return 1; }
void retro_get_system_info(struct sys_info *info) {
    memset(info, 0, sizeof(*info)); info->library_name = "GL test"; info->library_version = "1"; info->valid_extensions = "gltest"; info->need_fullpath = true;
}
void retro_get_system_av_info(struct av_info *info) {
    info->geometry.base_width = 320; info->geometry.base_height = 240; info->geometry.max_width = 640; info->geometry.max_height = 480;
    info->geometry.aspect_ratio = 4.0f / 3.0f; info->timing.fps = 60.0; info->timing.sample_rate = 44100.0;
}
void retro_set_controller_port_device(unsigned port, unsigned device) { (void)port; (void)device; }
void retro_reset(void) { frames = 0; }
bool retro_load_game(const void *info) {
    (void)info;
    unsigned preferred = 0;
    env(56, &preferred);
    memset(&hw, 0, sizeof(hw));
    hw.context_type = preferred ? (int)preferred : 3; hw.version_major = preferred == 7 ? 11 : 3; hw.version_minor = preferred == 7 ? 0 : 3;
    hw.context_reset = reset_cb; hw.context_destroy = destroy_cb; hw.depth = true; hw.stencil = true; hw.bottom_left_origin = true;
    if (!env(14, &hw)) return false;
    return true;
}
void retro_unload_game(void) {}
void retro_run(void) {
    unsigned w = frames >= 3 ? 400 : 320, h = frames >= 3 ? 300 : 240;
    uintptr_t fb = hw.get_current_framebuffer();
    if (fb) nonzero_fb = 1;
    pBindFramebuffer(0x8D40, (unsigned)fb);
    pViewport(0, 0, (int)w, (int)h);
    pDisable(0x0C11);
    pClearColor(0.0f, 0.0f, 1.0f, 1.0f); pClear(0x4000 | 0x100 | 0x400);
    pEnable(0x0C11);
    pScissor(0, (int)h - 8, 8, 8); pClearColor(1.0f, 0.0f, 0.0f, 1.0f); pClear(0x4000);
    pScissor((int)w - 8, 0, 8, 8); pClearColor(0.0f, 1.0f, 0.0f, 1.0f); pClear(0x4000);
    pDisable(0x0C11);
    frames++;
    video((const void *)(intptr_t)-1, w, h, 0);
}
size_t retro_serialize_size(void) { return sizeof(int); }
bool retro_serialize(void *data, size_t size) { if (size < sizeof(int)) return false; memcpy(data, &frames, sizeof(int)); return true; }
bool retro_unserialize(const void *data, size_t size) { if (size < sizeof(int)) return false; memcpy(&frames, data, sizeof(int)); return true; }
void *retro_get_memory_data(unsigned id) { (void)id; return NULL; }
size_t retro_get_memory_size(unsigned id) { (void)id; return 0; }
unsigned retro_get_region(void) { return 0; }
bool retro_load_game_special(unsigned t, const void *i, size_t n) { (void)t; (void)i; (void)n; return false; }
void retro_cheat_reset(void) {}
void retro_cheat_set(unsigned i, bool e, const char *c) { (void)i; (void)e; (void)c; }
