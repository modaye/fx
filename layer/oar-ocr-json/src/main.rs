//! PaddleOCR-json 兼容的常驻 OCR 子进程（stdin/stdout JSON 行协议）。
//!
//! 协议对齐 https://github.com/hiroi-sora/PaddleOCR-json ：
//! - 就绪后输出一行：`OCR init completed.`
//! - 每行请求 JSON：`{"image_path":"..."}` 或 `{"image_base64":"..."}`
//! - 每行响应 JSON：`{"code":100,"data":[{"box":[[x,y],...],"score":0.9,"text":"..."}]}`
//!
//! 默认 PP-OCRv6 Small（无 cls），模型首次运行自动下载。
//! 可选第一个参数：`tiny` / `small` / `medium`。

use std::io::{self, BufRead, Write};
use std::path::Path;

use base64::{engine::general_purpose::STANDARD as B64, Engine};
use image::RgbImage;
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
    let size = parse_size(std::env::args().nth(1).as_deref());
    let ocr = OAROCRBuilder::pp_ocrv6(size).build()?;

    // 与 PaddleOCR-json 一致：主程序靠这一行判断初始化完成。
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

fn parse_size(raw: Option<&str>) -> PpOcrV6Size {
    match raw.unwrap_or("small").trim().to_ascii_lowercase().as_str() {
        "tiny" => PpOcrV6Size::Tiny,
        "medium" => PpOcrV6Size::Medium,
        _ => PpOcrV6Size::Small,
    }
}

#[derive(Debug, Deserialize)]
struct Request {
    #[serde(default)]
    image_path: Option<String>,
    #[serde(default)]
    image_base64: Option<String>,
}

fn handle_request(ocr: &OAROCR, raw: &str) -> Result<Value, Box<dyn std::error::Error>> {
    let req: Request = serde_json::from_str(raw)?;
    let image = load_request_image(&req)?;
    let results = ocr.predict(vec![image])?;
    let Some(page) = results.into_iter().next() else {
        return Ok(json!({ "code": 101, "data": "图片中未识别出文字。" }));
    };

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

    if rows.is_empty() {
        Ok(json!({ "code": 101, "data": "图片中未识别出文字。" }))
    } else {
        Ok(json!({ "code": 100, "data": rows }))
    }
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
