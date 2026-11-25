//! oar-ocr 常驻子进程（stdin/stdout JSON 行协议）。
//!
//! - 就绪后输出一行：`OCR init completed.`
//! - 单图请求：`{"image_path":"..."}` 或 `{"image_base64":"..."}`
//! - 批量请求：`{"images_base64":["..."]}` 或 `{"images_path":["..."]}`
//! - 单图响应：`{"code":100,"data":[{"box":...,"score":...,"text":"..."}]}`
//! - 批量响应：`{"code":100,"data":[ [行...], [行...] ]}`（与入参顺序一致）
//!
//! 用法：
//! `oar-ocr-json [tiny|small|medium] [--device auto|cpu|directml]
//!              [--intra-threads N] [--inter-threads N]
//!              [--image-batch N] [--region-batch N]`
//!
//! ``--device auto``（默认）会探测已编译的加速器（Windows 上为 DirectML），
//! 不可用时自动回退 CPU，不要求用户安装 CUDA。

use std::io::{self, BufRead, Write};
use std::path::Path;

use base64::{engine::general_purpose::STANDARD as B64, Engine};
use image::RgbImage;
use oar_ocr::core::config::{OrtExecutionProvider, OrtSessionConfig};
use oar_ocr::prelude::*;
use oar_ocr::utils::image::load_image_from_memory;
use serde::Deserialize;
use serde_json::{json, Value};

fn main() {
    if let Err(err) = run() {
        let _ = writeln!(io::stderr(), "oar-ocr-json fatal: {err}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let opts = CliOptions::from_env_args();
    let ocr = build_ocr(&opts)?;

    // 主程序靠这一行判断初始化完成。
    println!("OCR init completed.");
    io::stdout().flush()?;

    let stdin = io::stdin();
    for line in stdin.lock().lines() {
        let line = line?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let response = match handle_request(&ocr, trimmed) {
            Ok(value) => value,
            Err(err) => json!({
                "code": 900,
                "data": err.to_string(),
            }),
        };
        println!("{response}");
        io::stdout().flush()?;
    }
    Ok(())
}

/// 命令行：模型尺寸 + 设备 + ORT / 批大小调优。
#[derive(Debug, Clone)]
struct CliOptions {
    size: PpOcrV6Size,
    /// ``auto`` / ``cpu`` / ``directml``
    device: String,
    intra_threads: Option<usize>,
    inter_threads: Option<usize>,
    image_batch: Option<usize>,
    region_batch: Option<usize>,
}

impl CliOptions {
    fn from_env_args() -> Self {
        let mut opts = Self {
            size: PpOcrV6Size::Small,
            device: "auto".to_string(),
            intra_threads: None,
            inter_threads: None,
            image_batch: None,
            region_batch: None,
        };
        let mut args = std::env::args().skip(1).peekable();
        while let Some(arg) = args.next() {
            match arg.as_str() {
                "--device" => {
                    if let Some(value) = args.next() {
                        opts.device = normalize_device(&value);
                    }
                }
                "--intra-threads" => {
                    opts.intra_threads = parse_usize_arg(args.next().as_deref());
                }
                "--inter-threads" => {
                    opts.inter_threads = parse_usize_arg(args.next().as_deref());
                }
                "--image-batch" => {
                    opts.image_batch = parse_usize_arg(args.next().as_deref());
                }
                "--region-batch" => {
                    opts.region_batch = parse_usize_arg(args.next().as_deref());
                }
                "tiny" | "small" | "medium" => {
                    opts.size = parse_size(Some(&arg));
                }
                other if other.starts_with('-') => {
                    let _ = writeln!(io::stderr(), "oar-ocr-json: ignore unknown flag {other}");
                }
                other => {
                    opts.size = parse_size(Some(other));
                }
            }
        }
        opts
    }
}

fn normalize_device(raw: &str) -> String {
    match raw.trim().to_ascii_lowercase().as_str() {
        "cpu" => "cpu".to_string(),
        "directml" | "dml" | "directml:0" | "dml:0" => "directml".to_string(),
        _ => "auto".to_string(),
    }
}

fn parse_usize_arg(raw: Option<&str>) -> Option<usize> {
    raw.and_then(|s| s.trim().parse::<usize>().ok()).filter(|n| *n >= 1)
}

fn parse_size(raw: Option<&str>) -> PpOcrV6Size {
    match raw.unwrap_or("small").trim().to_ascii_lowercase().as_str() {
        "tiny" => PpOcrV6Size::Tiny,
        "medium" => PpOcrV6Size::Medium,
        _ => PpOcrV6Size::Small,
    }
}

fn build_ocr(opts: &CliOptions) -> Result<OAROCR, Box<dyn std::error::Error>> {
    let mut builder = OAROCRBuilder::pp_ocrv6(opts.size);
    let mut cfg = match opts.device.as_str() {
        "cpu" => OrtSessionConfig::new(),
        "directml" => OrtSessionConfig::new().with_execution_providers(vec![
            OrtExecutionProvider::DirectML {
                device_id: Some(0),
            },
            OrtExecutionProvider::CPU,
        ]),
        // auto：探测 DirectML 等已编译加速器，失败则保留 CPU
        _ => OrtSessionConfig::auto(),
    };
    if let Some(n) = opts.intra_threads {
        cfg = cfg.with_intra_threads(n);
    }
    if let Some(n) = opts.inter_threads {
        cfg = cfg.with_inter_threads(n);
    }
    builder = builder.ort_session(cfg);
    if let Some(n) = opts.image_batch {
        builder = builder.image_batch_size(n);
    }
    if let Some(n) = opts.region_batch {
        builder = builder.region_batch_size(n);
    }
    let _ = writeln!(
        io::stderr(),
        "oar-ocr-json: size={:?} device={} intra={:?} inter={:?} image_batch={:?} region_batch={:?}",
        opts.size,
        opts.device,
        opts.intra_threads,
        opts.inter_threads,
        opts.image_batch,
        opts.region_batch
    );
    Ok(builder.build()?)
}

#[derive(Debug, Deserialize)]
struct Request {
    #[serde(default)]
    image_path: Option<String>,
    #[serde(default)]
    image_base64: Option<String>,
    #[serde(default)]
    images_path: Option<Vec<String>>,
    #[serde(default)]
    images_base64: Option<Vec<String>>,
}

fn handle_request(ocr: &OAROCR, raw: &str) -> Result<Value, Box<dyn std::error::Error>> {
    let req: Request = serde_json::from_str(raw)?;
    if req.images_base64.as_ref().is_some_and(|v| !v.is_empty())
        || req.images_path.as_ref().is_some_and(|v| !v.is_empty())
    {
        let images = load_batch_images(&req)?;
        return Ok(page_list_to_batch_response(ocr.predict(images)?));
    }
    let image = load_request_image(&req)?;
    Ok(page_to_single_response(
        ocr.predict(vec![image])?.into_iter().next(),
    ))
}

fn load_batch_images(req: &Request) -> Result<Vec<RgbImage>, Box<dyn std::error::Error>> {
    if let Some(paths) = req.images_path.as_ref().filter(|v| !v.is_empty()) {
        let mut out = Vec::with_capacity(paths.len());
        for path in paths {
            out.push(load_image(Path::new(path))?);
        }
        return Ok(out);
    }
    if let Some(items) = req.images_base64.as_ref().filter(|v| !v.is_empty()) {
        let mut out = Vec::with_capacity(items.len());
        for b64 in items {
            let bytes = B64.decode(b64)?;
            out.push(load_image_from_memory(&bytes)?);
        }
        return Ok(out);
    }
    Err("批量请求缺少 images_path 或 images_base64".into())
}

fn load_request_image(req: &Request) -> Result<RgbImage, Box<dyn std::error::Error>> {
    if let Some(path) = req.image_path.as_deref().filter(|p| !p.is_empty()) {
        return Ok(load_image(Path::new(path))?);
    }
    if let Some(b64) = req.image_base64.as_deref().filter(|p| !p.is_empty()) {
        let bytes = B64.decode(b64)?;
        return Ok(load_image_from_memory(&bytes)?);
    }
    Err("请求缺少 image_path 或 image_base64".into())
}

fn page_to_single_response(page: Option<OAROCRResult>) -> Value {
    let Some(page) = page else {
        return json!({ "code": 101, "data": "图片中未识别出文字。" });
    };
    let rows = rows_from_page(&page);
    if rows.is_empty() {
        json!({ "code": 101, "data": "图片中未识别出文字。" })
    } else {
        json!({ "code": 100, "data": rows })
    }
}

fn page_list_to_batch_response(pages: Vec<OAROCRResult>) -> Value {
    let data: Vec<Value> = pages
        .iter()
        .map(|page| Value::Array(rows_from_page(page)))
        .collect();
    json!({ "code": 100, "data": data })
}

fn rows_from_page(page: &OAROCRResult) -> Vec<Value> {
    let mut rows: Vec<Value> = Vec::new();
    for region in &page.text_regions {
        let Some((text, score)) = region.text_with_confidence() else {
            continue;
        };
        let text = text.trim();
        if text.is_empty() {
            continue;
        }
        let box_points: Vec<[f32; 2]> = region
            .bounding_box
            .points
            .iter()
            .map(|p| [p.x, p.y])
            .collect();
        rows.push(json!({
            "box": box_points,
            "score": score,
            "text": text,
        }));
    }
    rows
}
