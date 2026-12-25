// rawtool — 图片浏览器内置的 RAW 解码辅助程序（基于 LibRaw）
// 用法:
//   rawtool probe <input>                 输出 JSON 元数据（含内嵌缩略图信息）
//   rawtool thumb <input> <output>        提取内嵌缩略图（JPEG 或 PPM）
//   rawtool render <input> <output.ppm> [half|full]
//                                         解码 RAW 并写入二进制 PPM（P6）；full 使用 DHT 高质量去马赛克
// 退出码: 0 成功，2 打开失败，3 缩略图失败，4 解码失败，5 参数/IO 错误

#include <libraw/libraw.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <string>
#include <vector>

static std::string json_escape(const char *value) {
    std::string out;
    if (!value) return out;
    for (const unsigned char *p = reinterpret_cast<const unsigned char *>(value); *p; ++p) {
        switch (*p) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default:
            if (*p < 0x20 || *p == 0x7f) {
                char buf[8];
                std::snprintf(buf, sizeof(buf), "\\u%04x", *p);
                out += buf;
            } else {
                out.push_back(static_cast<char>(*p));
            }
        }
    }
    return out;
}

static std::string pick_lens(LibRaw &raw) {
    const char *lens = raw.imgdata.lens.Lens;
    if (lens && lens[0]) return std::string(lens);
    lens = raw.imgdata.lens.makernotes.Lens;
    if (lens && lens[0]) return std::string(lens);
    return std::string();
}

static std::string iso_time(time_t ts) {
    if (ts <= 0) return std::string();
    struct tm tmv;
    if (gmtime_r(&ts, &tmv) == nullptr) return std::string();
    char buf[32];
    std::strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M:%S", &tmv);
    return std::string(buf);
}

static const char *thumb_format_name(enum LibRaw_thumbnail_formats f) {
    switch (f) {
    case LIBRAW_THUMBNAIL_JPEG: return "jpeg";
    case LIBRAW_THUMBNAIL_BITMAP: return "bitmap";
    case LIBRAW_THUMBNAIL_BITMAP16: return "bitmap16";
    default: return "unknown";
    }
}

static int do_probe(const char *input) {
    LibRaw raw;
    int ret = raw.open_file(input);
    if (ret != LIBRAW_SUCCESS) {
        std::fprintf(stderr, "open_file failed: %s\n", libraw_strerror(ret));
        return 2;
    }

    bool thumb_ok = false;
    if (raw.unpack_thumb() == LIBRAW_SUCCESS && raw.imgdata.thumbnail.thumb != nullptr) {
        thumb_ok = true;
    }

    const auto &T = raw.imgdata.thumbnail;
    const auto &S = raw.imgdata.sizes;
    const auto &I = raw.imgdata.idata;
    const auto &O = raw.imgdata.other;
    const auto &L = raw.imgdata.lens;

    // LibRaw 部分型号把等效焦距放在 makernotes 或 lens 里，做一次兜底。
    double focal = O.focal_len;
    if (focal <= 0.0) {
        if (L.makernotes.CurFocal > 0.0f) focal = L.makernotes.CurFocal;
        else if (L.makernotes.FocalLengthIn35mmFormat > 0) focal = L.makernotes.FocalLengthIn35mmFormat;
    }
    std::string lens = pick_lens(raw);

    std::printf("{");
    std::printf("\"ok\":true,");
    std::printf("\"decoder\":\"LibRaw %s\",", LIBRAW_VERSION_STR);
    std::printf("\"make\":\"%s\",", json_escape(I.make).c_str());
    std::printf("\"model\":\"%s\",", json_escape(I.model).c_str());
    std::printf("\"normalized_make\":\"%s\",", json_escape(I.normalized_make).c_str());
    std::printf("\"normalized_model\":\"%s\",", json_escape(I.normalized_model).c_str());
    std::printf("\"lens\":\"%s\",", json_escape(lens.c_str()).c_str());
    std::printf("\"width\":%u,\"height\":%u,", S.width, S.height);
    std::printf("\"raw_width\":%u,\"raw_height\":%u,", S.raw_width, S.raw_height);
    std::printf("\"flip\":%d,", (int)S.flip);
    std::printf("\"iso\":%.1f,\"aperture\":%.2f,\"shutter\":%.6f,\"focal\":%.2f,", O.iso_speed, O.aperture, O.shutter, focal);
    std::printf("\"timestamp\":\"%s\",", json_escape(iso_time(O.timestamp).c_str()).c_str());
    std::printf("\"thumb_ok\":%s,\"thumb_format\":\"%s\",\"thumb_width\":%u,\"thumb_height\":%u,\"thumb_colors\":%d",
                thumb_ok ? "true" : "false", thumb_format_name(T.tformat), (unsigned)T.twidth, (unsigned)T.theight, (int)T.tcolors);
    // 保留一个字段给调用方判断是否是 Foveon / DNG 等特殊格式
    std::printf(",\"is_foveon\":%s,\"dng_version\":%u", I.is_foveon ? "true" : "false", (unsigned)I.dng_version);
    std::printf("}\n");
    return 0;
}

static int do_thumb(const char *input, const char *output) {
    LibRaw raw;
    int ret = raw.open_file(input);
    if (ret != LIBRAW_SUCCESS) return 2;
    ret = raw.unpack_thumb();
    if (ret != LIBRAW_SUCCESS) {
        std::fprintf(stderr, "unpack_thumb failed: %s\n", libraw_strerror(ret));
        return 3;
    }
    ret = raw.dcraw_thumb_writer(output);
    if (ret != 0) {
        std::fprintf(stderr, "write thumbnail failed: %s\n", libraw_strerror(ret));
        return 3;
    }
    return 0;
}

static int do_render(const char *input, const char *output, int half_size) {
    LibRaw raw;
    int ret = raw.open_file(input);
    if (ret != LIBRAW_SUCCESS) {
        std::fprintf(stderr, "open_file failed: %s\n", libraw_strerror(ret));
        return 2;
    }
    ret = raw.unpack();
    if (ret != LIBRAW_SUCCESS) {
        std::fprintf(stderr, "unpack failed: %s\n", libraw_strerror(ret));
        return 4;
    }

    auto &p = raw.imgdata.params;
    p.use_camera_wb = 1;
    p.use_auto_wb = 0;
    p.output_color = 1;      // sRGB
    p.output_bps = 8;
    p.half_size = half_size ? 1 : 0;
    // 预览可以用线性插值求快；全分辨率原图必须用高质量去马赛克，否则细节发糊。
    // 11 = DHT（高质量、较慢），X-Trans 传感器自动走 3-pass 高质量插值。
    p.user_qual = half_size ? 0 : 11;
    p.no_auto_bright = 0;
    p.auto_bright_thr = 0.01f;
    p.output_tiff = 0;
    p.fbdd_noiserd = 0;
    p.user_flip = -1;        // 按相机方向自动旋转

    ret = raw.dcraw_process();
    if (ret != LIBRAW_SUCCESS) {
        std::fprintf(stderr, "dcraw_process failed: %s\n", libraw_strerror(ret));
        return 4;
    }

    int errcode = 0;
    libraw_processed_image_t *img = raw.dcraw_make_mem_image(&errcode);
    if (errcode != LIBRAW_SUCCESS || img == nullptr) {
        std::fprintf(stderr, "dcraw_make_mem_image failed: %s\n", libraw_strerror(errcode));
        return 4;
    }
    if (img->type != LIBRAW_IMAGE_BITMAP || img->colors != 3 || img->bits != 8) {
        std::fprintf(stderr, "unexpected image format: type=%d colors=%u bits=%u\n", (int)img->type, (unsigned)img->colors, (unsigned)img->bits);
        LibRaw::dcraw_clear_mem(img);
        return 4;
    }

    FILE *fp = std::fopen(output, "wb");
    if (!fp) {
        std::fprintf(stderr, "open output failed\n");
        LibRaw::dcraw_clear_mem(img);
        return 5;
    }
    std::fprintf(fp, "P6\n%u %u\n255\n", (unsigned)img->width, (unsigned)img->height);
    size_t data_size = (size_t)img->width * img->height * 3;
    bool write_ok = std::fwrite(img->data, 1, data_size, fp) == data_size;
    if (std::fclose(fp) != 0) write_ok = false;
    LibRaw::dcraw_clear_mem(img);
    if (!write_ok) {
        std::fprintf(stderr, "write output failed\n");
        std::remove(output);
        return 5;
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 3) {
        std::fprintf(stderr, "usage: rawtool probe <input> | thumb <input> <out> | render <input> <out.ppm> [half|full]\n");
        return 5;
    }
    std::string cmd = argv[1];
    if (cmd == "probe") return do_probe(argv[2]);
    if (cmd == "thumb" && argc >= 4) return do_thumb(argv[2], argv[3]);
    if (cmd == "render" && argc >= 4) {
        int half = 1;
        if (argc >= 5 && std::strcmp(argv[4], "full") == 0) half = 0;
        return do_render(argv[2], argv[3], half);
    }
    std::fprintf(stderr, "invalid arguments\n");
    return 5;
}