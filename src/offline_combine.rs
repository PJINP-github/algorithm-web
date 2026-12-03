//! 多份离线包合并。行为对齐 rebuild_sources.py 的 c 模式，在进程内完成，不再启动 Python。

use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Map, Value};

pub fn missing_image_bytes(project_root: &Path) -> Vec<u8> {
    let path = project_root.join("sources/images/Image_missing.jpg");
    fs::read(path).unwrap_or_else(|_| vec![0xFF, 0xD8, 0xFF, 0xD9])
}

pub fn combine_packages(
    packages: &[PathBuf],
    output_dir: &Path,
    missing_image: &[u8],
) -> Result<PathBuf, String> {
    if packages.is_empty() {
        return Err("没有可合并的离线包".to_owned());
    }
    fs::create_dir_all(output_dir).map_err(|error| format!("创建合并目录失败：{error}"))?;
    let temp_root = std::env::temp_dir().join(format!(
        "algorithmweb-combine-{}-{}",
        std::process::id(),
        unix_millis()
    ));
    fs::create_dir_all(&temp_root).map_err(|error| format!("创建合并临时目录失败：{error}"))?;
    let result = combine_in(packages, output_dir, missing_image, &temp_root);
    let _ = fs::remove_dir_all(&temp_root);
    result
}

fn combine_in(
    packages: &[PathBuf],
    output_dir: &Path,
    missing_image: &[u8],
    temp_root: &Path,
) -> Result<PathBuf, String> {
    let mut pairs = Vec::new();
    for (index, package) in packages.iter().enumerate() {
        let outer_root = temp_root.join(format!("outer_{}", index + 1));
        extract_zip(package, &outer_root)?;
        match find_inner_pairs(&outer_root) {
            Ok(found) => {
                for pair in found {
                    pairs.push(Pair {
                        accuracy_zip: pair.accuracy_zip,
                        image_zip: pair.image_zip,
                    });
                }
            }
            Err(error) => {
                eprintln!("跳过无内层 ZIP 的外层包 {}：{error}", package.display());
            }
        }
    }
    if pairs.is_empty() {
        return Err("未找到任何可配对的内层 ZIP".to_owned());
    }

    let mut merged_items: HashMap<String, Vec<Value>> = HashMap::new();
    let mut algo_order = Vec::new();
    let mut base_accuracy: Option<Value> = None;
    let mut base_image: Option<Value> = None;
    let merged_image_root = temp_root.join("merged_image");
    let merged_image_dir = merged_image_root.join("image");
    let mut used_names: HashMap<String, HashSet<String>> = HashMap::new();

    for (pair_index, pair) in pairs.iter().enumerate() {
        let pair_root = temp_root.join(format!("pair_{pair_index}"));
        let accuracy_root = pair_root.join("accuracy");
        let image_root_zip = pair_root.join("image_result");
        extract_zip(&pair.accuracy_zip, &accuracy_root)?;
        extract_zip(&pair.image_zip, &image_root_zip)?;
        let accuracy_json_path = find_single_file(&accuracy_root, "accuracy.json")?;
        let image_json_path = find_single_file(&image_root_zip, "image.json")?;
        let accuracy_json = read_json(&accuracy_json_path)?;
        let image_json = read_json(&image_json_path)?;
        let image_root = find_image_root(&image_root_zip, &image_json_path)?;
        if base_accuracy.is_none() {
            base_accuracy = Some(accuracy_json.clone());
        }
        if base_image.is_none() {
            base_image = Some(image_json);
        }
        let prefix = format!("p{:02}_", pair_index + 1);
        let statistics = accuracy_json
            .pointer("/data/statistic")
            .and_then(Value::as_array)
            .cloned()
            .ok_or_else(|| {
                format!(
                    "accuracy.json 缺少 data.statistic 数组：{}",
                    pair.accuracy_zip.display()
                )
            })?;
        for stat in statistics {
            let Some(stat) = stat.as_object() else {
                continue;
            };
            let algo_type = stat
                .get("algoType")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_owned();
            if algo_type.is_empty() {
                continue;
            }
            if !merged_items.contains_key(&algo_type) {
                merged_items.insert(algo_type.clone(), Vec::new());
                algo_order.push(algo_type.clone());
            }
            let target_dir = merged_image_dir.join(&algo_type);
            fs::create_dir_all(&target_dir).map_err(|error| format!("创建图片目录失败：{error}"))?;
            let names = used_names.entry(algo_type.clone()).or_default();
            let images = stat
                .get("imagesData")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            for item in images {
                let Some(mut item) = item.as_object().cloned() else {
                    continue;
                };
                let original_name = item
                    .get("imageName")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim()
                    .to_owned();
                if original_name.is_empty() {
                    continue;
                }
                let source_image = image_root.join(&algo_type).join(&original_name);
                let missing = !source_image.is_file();
                if missing {
                    eprintln!("多包合并图片缺失，使用占位图：{}", source_image.display());
                }
                let candidate = unique_image_name(&prefix, &original_name, names);
                names.insert(candidate.to_lowercase());
                let target_image = target_dir.join(&candidate);
                if missing {
                    fs::write(&target_image, missing_image)
                        .map_err(|error| format!("写入占位图失败：{error}"))?;
                } else {
                    fs::copy(&source_image, &target_image)
                        .map_err(|error| format!("复制图片失败：{error}"))?;
                }
                item.insert("imageName".to_owned(), Value::String(candidate));
                merged_items
                    .get_mut(&algo_type)
                    .expect("algo inserted")
                    .push(Value::Object(item));
            }
        }
    }

    let mut base_accuracy = base_accuracy.ok_or_else(|| "没有可合并的 accuracy.json".to_owned())?;
    let statistic = algo_order
        .iter()
        .map(|algo_type| {
            let mut object = Map::new();
            object.insert("algoType".to_owned(), Value::String(algo_type.clone()));
            object.insert(
                "imagesData".to_owned(),
                Value::Array(merged_items.remove(algo_type).unwrap_or_default()),
            );
            Value::Object(object)
        })
        .collect();
    ensure_object(base_accuracy.pointer_mut("/data"))?;
    if let Some(data) = base_accuracy.pointer_mut("/data") {
        if let Some(object) = data.as_object_mut() {
            object.insert("statistic".to_owned(), Value::Array(statistic));
        }
    }
    let base_image = base_image.unwrap_or_else(|| Value::Object(Map::new()));
    let merged_accuracy_root = temp_root.join("merged_accuracy");
    fs::create_dir_all(&merged_accuracy_root).map_err(|error| format!("创建目录失败：{error}"))?;
    write_json(&merged_accuracy_root.join("accuracy.json"), &base_accuracy)?;
    write_json(&merged_image_root.join("image.json"), &base_image)?;

    let task_id = stamp_now();
    let inner_accuracy = temp_root.join(format!("accuracy_{task_id}.zip"));
    let inner_image = temp_root.join(format!("image_result_{task_id}.zip"));
    zip_dir(&merged_accuracy_root, &inner_accuracy)?;
    zip_dir(&merged_image_root, &inner_image)?;
    let final_zip = unique_path(output_dir.join(format!("combined_{task_id}.zip")));
    build_outer_zip(&inner_accuracy, &inner_image, &final_zip)?;
    Ok(final_zip)
}

struct Pair {
    accuracy_zip: PathBuf,
    image_zip: PathBuf,
}

struct InnerPair {
    accuracy_zip: PathBuf,
    image_zip: PathBuf,
}

fn ensure_object(value: Option<&mut Value>) -> Result<(), String> {
    match value {
        Some(Value::Object(_)) => Ok(()),
        Some(slot) => {
            *slot = Value::Object(Map::new());
            Ok(())
        }
        None => Err("accuracy.json 缺少 data 对象".to_owned()),
    }
}

fn unique_image_name(prefix: &str, original_name: &str, used: &HashSet<String>) -> String {
    let path = Path::new(original_name);
    let suffix = path
        .extension()
        .and_then(|value| value.to_str())
        .map(|value| format!(".{}", value.to_lowercase()))
        .filter(|value| value != ".")
        .unwrap_or_else(|| ".jpg".to_owned());
    let stem = path
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("image");
    let mut candidate = format!("{prefix}{stem}{suffix}");
    let mut counter = 2;
    while used.contains(&candidate.to_lowercase()) {
        candidate = format!("{prefix}{stem}_{counter}{suffix}");
        counter += 1;
    }
    candidate
}

fn find_inner_pairs(extracted: &Path) -> Result<Vec<InnerPair>, String> {
    let mut accuracy = HashMap::new();
    let mut image = HashMap::new();
    let mut zips = Vec::new();
    collect_zips(extracted, &mut zips);
    for zip_path in zips {
        let Some(name) = zip_path.file_name().and_then(|value| value.to_str()) else {
            continue;
        };
        let lower = name.to_lowercase();
        let Some(body) = lower.strip_suffix(".zip") else {
            continue;
        };
        let (kind, suffix) = if let Some(suffix) = body.strip_prefix("accuracy_") {
            ("accuracy", suffix.to_owned())
        } else if let Some(suffix) = body.strip_prefix("image_result_") {
            ("image", suffix.to_owned())
        } else {
            continue;
        };
        let target = if kind == "accuracy" {
            &mut accuracy
        } else {
            &mut image
        };
        if target.contains_key(&suffix) {
            return Err(format!("重复的内层 ZIP 后缀 {suffix}"));
        }
        target.insert(suffix, zip_path);
    }
    let mut suffixes: Vec<String> = accuracy
        .keys()
        .filter(|suffix| image.contains_key(*suffix))
        .cloned()
        .collect();
    suffixes.sort_by(|left, right| natural_key(left).cmp(&natural_key(right)));
    if suffixes.is_empty() {
        return Err(format!("未找到可配对的内层 ZIP：{}", extracted.display()));
    }
    Ok(suffixes
        .into_iter()
        .map(|suffix| InnerPair {
            accuracy_zip: accuracy.remove(&suffix).expect("suffix present"),
            image_zip: image.remove(&suffix).expect("suffix present"),
        })
        .collect())
}

fn collect_zips(dir: &Path, output: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_zips(&path, output);
        } else if path
            .extension()
            .and_then(|value| value.to_str())
            .is_some_and(|value| value.eq_ignore_ascii_case("zip"))
        {
            output.push(path);
        }
    }
}

fn find_single_file(root: &Path, name: &str) -> Result<PathBuf, String> {
    let mut matches = Vec::new();
    find_named(root, name, &mut matches);
    match matches.len() {
        0 => Err(format!("未找到 {name}：{}", root.display())),
        1 => Ok(matches.remove(0)),
        _ => Err(format!("找到多个 {name}")),
    }
}

fn find_named(dir: &Path, name: &str, output: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            find_named(&path, name, output);
        } else if path.file_name().and_then(|value| value.to_str()) == Some(name) {
            output.push(path);
        }
    }
}

fn find_image_root(extracted: &Path, image_json: &Path) -> Result<PathBuf, String> {
    if let Some(parent) = image_json.parent() {
        let sibling = parent.join("image");
        if sibling.is_dir() {
            return Ok(sibling);
        }
    }
    let mut matches = Vec::new();
    find_dirs_named(extracted, "image", &mut matches);
    match matches.len() {
        1 => Ok(matches.remove(0)),
        0 => Err(format!("未找到 image 目录：{}", extracted.display())),
        _ => Err("找到多个 image 目录".to_owned()),
    }
}

fn find_dirs_named(dir: &Path, name: &str, output: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            if path.file_name().and_then(|value| value.to_str()) == Some(name) {
                output.push(path.clone());
            }
            find_dirs_named(&path, name, output);
        }
    }
}

fn read_json(path: &Path) -> Result<Value, String> {
    let bytes = fs::read(path).map_err(|error| format!("读取 {} 失败：{error}", path.display()))?;
    let bytes = bytes
        .strip_prefix(b"\xef\xbb\xbf")
        .unwrap_or(bytes.as_slice());
    serde_json::from_slice(bytes).map_err(|error| format!("解析 {} 失败：{error}", path.display()))
}

fn write_json(path: &Path, value: &Value) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("创建目录失败：{error}"))?;
    }
    let mut body = serde_json::to_vec_pretty(value).map_err(|error| format!("写出 JSON 失败：{error}"))?;
    body.push(b'\n');
    fs::write(path, body).map_err(|error| format!("写出 {} 失败：{error}", path.display()))
}

fn extract_zip(zip_path: &Path, dest: &Path) -> Result<(), String> {
    if !zip_path.is_file() {
        return Err(format!("压缩包不存在：{}", zip_path.display()));
    }
    let file = File::open(zip_path).map_err(|error| format!("打开压缩包失败：{error}"))?;
    let mut archive = zip::ZipArchive::new(file).map_err(|error| {
        format!("文件不是有效 ZIP：{}：{error}", zip_path.display())
    })?;
    fs::create_dir_all(dest).map_err(|error| format!("创建解压目录失败：{error}"))?;
    let dest_root = dest
        .canonicalize()
        .map_err(|error| format!("解析解压目录失败：{error}"))?;
    for index in 0..archive.len() {
        let mut entry = archive
            .by_index(index)
            .map_err(|error| format!("读取 ZIP 条目失败：{error}"))?;
        let raw_name = entry.name().replace('\\', "/");
        if raw_name.is_empty() || raw_name == "/" {
            continue;
        }
        if raw_name.starts_with('/') || raw_name.split('/').any(|part| part == "..") {
            return Err(format!("ZIP 条目路径不安全：{raw_name}"));
        }
        let target = dest.join(PathBuf::from(&raw_name));
        if entry.is_dir() || raw_name.ends_with('/') {
            fs::create_dir_all(&target).map_err(|error| format!("创建目录失败：{error}"))?;
            continue;
        }
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|error| format!("创建目录失败：{error}"))?;
        }
        let mut output = File::create(&target).map_err(|error| format!("写出条目失败：{error}"))?;
        io::copy(&mut entry, &mut output).map_err(|error| format!("解压条目失败：{error}"))?;
        let resolved = target
            .canonicalize()
            .map_err(|error| format!("解析条目路径失败：{error}"))?;
        if !resolved.starts_with(&dest_root) {
            let _ = fs::remove_file(&target);
            return Err(format!("ZIP 条目越界：{raw_name}"));
        }
    }
    Ok(())
}

pub(crate) fn zip_dir(source_dir: &Path, target_zip: &Path) -> Result<(), String> {
    if let Some(parent) = target_zip.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("创建目录失败：{error}"))?;
    }
    let file = File::create(target_zip).map_err(|error| format!("创建压缩包失败：{error}"))?;
    let mut writer = zip::ZipWriter::new(file);
    let options = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);
    let mut files = Vec::new();
    collect_files_sorted(source_dir, source_dir, &mut files);
    files.sort_by(|left, right| natural_key(left).cmp(&natural_key(right)));
    for relative in files {
        writer
            .start_file(relative.replace('\\', "/"), options)
            .map_err(|error| format!("写入 ZIP 条目失败：{error}"))?;
        let bytes = fs::read(source_dir.join(&relative))
            .map_err(|error| format!("读取待打包文件失败：{error}"))?;
        writer
            .write_all(&bytes)
            .map_err(|error| format!("写入 ZIP 内容失败：{error}"))?;
    }
    writer
        .finish()
        .map_err(|error| format!("完成压缩包失败：{error}"))?;
    Ok(())
}

fn collect_files_sorted(root: &Path, dir: &Path, output: &mut Vec<String>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_files_sorted(root, &path, output);
        } else if path.is_file() {
            if let Ok(relative) = path.strip_prefix(root) {
                output.push(relative.to_string_lossy().replace('\\', "/"));
            }
        }
    }
}

fn build_outer_zip(accuracy_zip: &Path, image_zip: &Path, target_zip: &Path) -> Result<(), String> {
    if let Some(parent) = target_zip.parent() {
        fs::create_dir_all(parent).map_err(|error| format!("创建目录失败：{error}"))?;
    }
    let file = File::create(target_zip).map_err(|error| format!("创建外层包失败：{error}"))?;
    let mut writer = zip::ZipWriter::new(file);
    let options = zip::write::SimpleFileOptions::default()
        .compression_method(zip::CompressionMethod::Deflated);
    for inner in [accuracy_zip, image_zip] {
        let name = inner
            .file_name()
            .and_then(|value| value.to_str())
            .ok_or_else(|| "内层包文件名无效".to_owned())?;
        writer
            .start_file(name, options)
            .map_err(|error| format!("写入外层条目失败：{error}"))?;
        let bytes = fs::read(inner).map_err(|error| format!("读取内层包失败：{error}"))?;
        writer
            .write_all(&bytes)
            .map_err(|error| format!("写入外层内容失败：{error}"))?;
    }
    writer
        .finish()
        .map_err(|error| format!("完成外层包失败：{error}"))?;
    let file = File::open(target_zip).map_err(|error| format!("复查外层包失败：{error}"))?;
    let archive = zip::ZipArchive::new(file).map_err(|error| format!("外层包无效：{error}"))?;
    let mut names: Vec<String> = archive.file_names().map(str::to_owned).collect();
    names.sort();
    let expected = vec![
        accuracy_zip
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("")
            .to_owned(),
        image_zip
            .file_name()
            .and_then(|value| value.to_str())
            .unwrap_or("")
            .to_owned(),
    ];
    let mut expected = expected;
    expected.sort();
    if names != expected {
        return Err(format!("外层 ZIP 条目不符合预期：{names:?}"));
    }
    Ok(())
}

fn natural_key(value: &str) -> Vec<Natural<'_>> {
    let mut parts = Vec::new();
    let mut rest = value;
    while !rest.is_empty() {
        let digit = rest.chars().next().is_some_and(|ch| ch.is_ascii_digit());
        let split = rest
            .char_indices()
            .find(|(_, ch)| ch.is_ascii_digit() != digit)
            .map(|(index, _)| index)
            .unwrap_or(rest.len());
        let (head, tail) = rest.split_at(split);
        if digit {
            parts.push(Natural::Number(head.parse::<u128>().unwrap_or(0)));
        } else if !head.is_empty() {
            parts.push(Natural::Text(head));
        }
        rest = tail;
    }
    parts
}

#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum Natural<'a> {
    Number(u128),
    Text(&'a str),
}

fn unique_path(path: PathBuf) -> PathBuf {
    if !path.exists() {
        return path;
    }
    let parent = path.parent().unwrap_or(Path::new("."));
    let stem = path
        .file_stem()
        .and_then(|value| value.to_str())
        .unwrap_or("combined");
    let suffix = path
        .extension()
        .and_then(|value| value.to_str())
        .map(|value| format!(".{value}"))
        .unwrap_or_default();
    for index in 2..10_000 {
        let candidate = parent.join(format!("{stem}-{index}{suffix}"));
        if !candidate.exists() {
            return candidate;
        }
    }
    path
}

fn stamp_now() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_secs())
        .unwrap_or(0);
    format!("{secs}")
}

fn unix_millis() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_millis())
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;

    fn write_zip(path: &Path, files: &[(&str, &[u8])]) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        let file = File::create(path).unwrap();
        let mut writer = zip::ZipWriter::new(file);
        let options = zip::write::SimpleFileOptions::default()
            .compression_method(zip::CompressionMethod::Stored);
        for (name, bytes) in files {
            writer.start_file(*name, options).unwrap();
            writer.write_all(bytes).unwrap();
        }
        writer.finish().unwrap();
    }

    fn accuracy(algo: &str, image: &str) -> Vec<u8> {
        format!(
            r#"{{"stationSN":"S1","data":{{"statistic":[{{"algoType":"{algo}","imagesData":[{{"imageName":"{image}","recognition":"灯灭"}}]}}]}}}}"#
        )
        .into_bytes()
    }

    #[test]
    fn combines_two_packages_and_prefixes_images() {
        let root = std::env::temp_dir().join(format!("aw-combine-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let make = |dir: &str, image: &str| {
            let dir = root.join(dir);
            write_zip(
                &dir.join("accuracy_1.zip"),
                &[("accuracy.json", accuracy("meter", image).as_slice())],
            );
            write_zip(
                &dir.join("image_result_1.zip"),
                &[
                    ("image.json", br#"{"ok":true}"#),
                    (&format!("image/meter/{image}"), b"img"),
                ],
            );
            let outer = root.join(format!("{dir_name}.zip", dir_name = dir.file_name().unwrap().to_str().unwrap()));
            write_zip(
                &outer,
                &[
                    (
                        "accuracy_1.zip",
                        &fs::read(dir.join("accuracy_1.zip")).unwrap(),
                    ),
                    (
                        "image_result_1.zip",
                        &fs::read(dir.join("image_result_1.zip")).unwrap(),
                    ),
                ],
            );
            outer
        };
        let first = make("a", "one.jpg");
        let second = make("b", "two.jpg");
        let output = root.join("out");
        let combined = combine_packages(&[first, second], &output, b"missing").unwrap();
        assert!(combined.is_file());
        let file = File::open(&combined).unwrap();
        let mut outer = zip::ZipArchive::new(file).unwrap();
        let mut names: Vec<String> = outer.file_names().map(str::to_owned).collect();
        names.sort();
        assert!(names.iter().any(|name| name.starts_with("accuracy_")));
        assert!(names.iter().any(|name| name.starts_with("image_result_")));
        let accuracy_name = names.iter().find(|name| name.starts_with("accuracy_")).unwrap().clone();
        let mut accuracy_bytes = Vec::new();
        outer.by_name(&accuracy_name).unwrap().read_to_end(&mut accuracy_bytes).unwrap();
        let nested_path = output.join("nested-accuracy.zip");
        fs::write(&nested_path, &accuracy_bytes).unwrap();
        let nested_dir = output.join("nested");
        extract_zip(&nested_path, &nested_dir).unwrap();
        let text = fs::read_to_string(find_single_file(&nested_dir, "accuracy.json").unwrap()).unwrap();
        assert!(text.contains("p01_one.jpg"), "{text}");
        assert!(text.contains("p02_two.jpg"), "{text}");
        assert!(text.contains("\"stationSN\": \"S1\"") || text.contains("\"stationSN\":\"S1\""));
        let _ = fs::remove_dir_all(&root);
    }
}
