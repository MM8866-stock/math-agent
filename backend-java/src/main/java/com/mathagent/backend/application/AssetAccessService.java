/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/AssetAccessService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.integration.storage.AuthorizedAsset;
import com.mathagent.backend.integration.storage.AuthorizedAssetReader;
import com.mathagent.backend.integration.storage.OpenedAsset;
import com.mathagent.backend.persistence.AssetQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.io.IOException;
import java.util.UUID;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 已有资产读取的授权层，对照 Python {@code app/api/papers.py}、{@code question_figures.py}、{@code imports.py}、
 * {@code reviews.py} 各自「先查行、再解析存储键」的链路。
 *
 * <p>这里只把数据库行翻译成 {@link AuthorizedAsset}：客户端永远给不出磁盘路径，读取器也只接受这个值对象。 授权失败与打开失败都收敛成各自的稳定异常，由 {@code
 * ApiErrors} 映射成 Python 原有的码与消息。
 */
@Service
public class AssetAccessService {
  /** 与 Python {@code MAX_IMAGE_BYTES} 一致：题图与预览图的上限都是 8 MiB。 */
  private static final long MAX_IMAGE_BYTES = 8L * 1024 * 1024;

  /** 与 Python {@code MAX_ASSET_BYTES} 一致：材料产物上限 8 MiB。 */
  private static final long MAX_ASSET_BYTES = 8L * 1024 * 1024;

  /** 逐题确认材料的 schema 版本。 */
  private static final String SCHEMA_VERSION = "question-source-bundle-v1";

  /** 候选来源证据里 mineru 原图的上限是 20 MiB。 */
  private static final long MAX_EVIDENCE_BYTES = 20L * 1024 * 1024;

  /** 候选配图允许的四种图片类型，与 Python 的集合逐项一致。 */
  private static final java.util.Set<String> ALLOWED_IMAGE_TYPES =
      java.util.Set.of("image/png", "image/jpeg", "image/gif", "image/webp");

  private static final ObjectMapper JSON = new ObjectMapper();

  /** 片段 ID 的形状，与 Python {@code _PART_ID_RE} 一致。 */
  private static final java.util.regex.Pattern PART_ID =
      java.util.regex.Pattern.compile("^[A-Za-z0-9_-]{1,64}$");

  private final AssetQueries assets;
  private final AuthorizedAssetReader reader;
  private final ReviewQueryService reviews;

  /** 注入只读取数、安全读取器与候选授权链。 */
  public AssetAccessService(
      AssetQueries assets, AuthorizedAssetReader reader, ReviewQueryService reviews) {
    this.assets = assets;
    this.reader = reader;
    this.reviews = reviews;
  }

  /** 已授权并核验完成的资产：控制器用它组装响应头，用完必须关闭。 */
  public record Served(OpenedAsset opened, AuthorizedAsset asset, String disposition)
      implements AutoCloseable {
    /** 释放文件句柄。 */
    @Override
    public void close() throws IOException {
      opened.close();
    }
  }

  /**
   * 试卷标准 PDF：试卷不存在与「试卷没有可用标准文件」是两条不同的 404。
   *
   * <p>对照 Python {@code get_paper_standard_pdf}：先 {@code paper_or_404}，再判 {@code standard_file_id}，
   * 最后取文件行；路径越界或不是普通文件也走同一条消息。
   */
  @Transactional(readOnly = true)
  public Served openPaperStandardPdf(UUID paperId) {
    AssetQueries.PaperFile paper = assets.paperFile(paperId);
    if (paper == null) throw new PaperService.PaperNotFound();
    if (paper.standardFileId() == null) throw new StandardPdfNotFound();
    AssetQueries.FileRow file = assets.file(paper.standardFileId());
    if (file == null) throw new StandardPdfNotFound();
    try {
      AuthorizedAsset asset =
          new AuthorizedAsset(
              file.storageKey(), "application/pdf", null, null, file.originalFilename());
      return new Served(reader.open(asset), asset, "inline");
    } catch (AuthorizedAssetReader.NotFound error) {
      throw new StandardPdfNotFound();
    } catch (AuthorizedAssetReader.Mismatch error) {
      throw new VersionConflict();
    } catch (AuthorizedAssetReader.StorageAccessException error) {
      // 平台不支持安全打开或其它读取失败：失败关闭，不用普通读取顶上。
      throw new StorageUnavailable();
    }
  }

  /**
   * 题图：先要求题目确实关联了该产物，再按产物类型分流。
   *
   * <p>对照 Python {@code get_question_figure}：{@code mineru_image} 直接回原图（带 inline 文件名）； {@code
   * question_figure} 必须先过来源元数据、{@code checksum == files.sha256} 与 8MiB 上限，再在读取器里 用同一句柄核验实读摘要，且响应不带
   * Content-Disposition。
   */
  @Transactional(readOnly = true)
  public Served openQuestionFigure(UUID questionId, UUID artifactId) {
    if (!assets.figureReference(questionId, artifactId)) throw new QuestionFigureNotFound();
    AssetQueries.ArtifactRow artifact = assets.artifact(artifactId);
    if (artifact == null) throw new QuestionFigureNotFound();
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if ("mineru_image".equals(artifact.artifactType())) {
      requireImage(file);
      AuthorizedAsset asset =
          new AuthorizedAsset(
              file.storageKey(), file.mimeType(), null, null, file.originalFilename());
      return open(asset, "inline", QuestionFigureNotFound::new);
    }
    if (!"question_figure".equals(artifact.artifactType())) throw new QuestionFigureNotFound();
    if (file == null || file.sizeBytes() > MAX_IMAGE_BYTES) {
      throw new QuestionFigureVerificationFailed();
    }
    // 来源元数据必须先齐备，否则连字节都不该读。
    if (!verifiedMetadata(artifact, file)) throw new QuestionFigureVerificationFailed();
    requireImage(file);
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            file.mimeType(),
            file.sizeBytes(),
            artifact.checksum(),
            file.originalFilename());
    // question_figure 分支的响应不带 Content-Disposition。
    return open(asset, null, QuestionFigureVerificationFailed::new);
  }

  /** 打开并按失败类型映射；{@code notFound} 决定「未找到」用哪个异常。 */
  private Served open(
      AuthorizedAsset asset,
      String disposition,
      java.util.function.Supplier<RuntimeException> notFound) {
    try {
      return new Served(reader.open(asset), asset, disposition);
    } catch (AuthorizedAssetReader.NotFound error) {
      throw notFound.get();
    } catch (AuthorizedAssetReader.Mismatch error) {
      throw new VersionConflict();
    } catch (AuthorizedAssetReader.StorageAccessException error) {
      throw new StorageUnavailable();
    }
  }

  /** 只有 {@code image/*} 的文件行才能作为题图响应；其余按未找到处理。 */
  private static void requireImage(AssetQueries.FileRow file) {
    if (file == null || file.mimeType() == null || !file.mimeType().startsWith("image/")) {
      throw new QuestionFigureNotFound();
    }
  }

  /** 来源元数据与原件摘要的一致性判定，逐条对齐 Python {@code referenced_figure_bytes} 的前置条件。 */
  private static boolean verifiedMetadata(
      AssetQueries.ArtifactRow artifact, AssetQueries.FileRow file) {
    JsonNode metadata = parse(artifact.metadataJson());
    String derivedFrom = text(metadata, "derived_from");
    return ("confirmed_part_png".equals(derivedFrom) || "zjw_content_asset".equals(derivedFrom))
        && !blank(text(metadata, "source_part_id"))
        && !blank(text(metadata, "bundle_hash"))
        && !blank(text(metadata, "question_key"))
        && artifact.checksum() != null
        && artifact.checksum().equals(file.sha256());
  }

  /** 宽松解析产物元数据文本；缺失或非法都按空对象处理。 */
  private static JsonNode parse(String value) {
    if (value == null) return null;
    try {
      return JSON.readTree(value);
    } catch (JsonProcessingException error) {
      return null;
    }
  }

  private static String text(JsonNode node, String field) {
    if (node == null || !node.isObject()) return null;
    JsonNode value = node.get(field);
    return value != null && value.isTextual() ? value.asText() : null;
  }

  private static boolean blank(String value) {
    return value == null || value.isEmpty();
  }

  /**
   * 候选配图：可审核任务判定、figures 包含判定与产物可见性判定都在一条查询与一次属性检查里完成。
   *
   * <p>对照 Python {@code read_candidate_figure}。MIME 只允许四种图片；{@code question_figure} 还要来源元数据
   * 齐备才可见。上限按类型区分：{@code question_figure} 是 8 MiB，其余是 20 MiB。响应不带 Content-Disposition。
   */
  @Transactional(readOnly = true)
  public Served openCandidateFigure(UUID candidateId, UUID artifactId) {
    AssetQueries.ArtifactRow artifact = assets.candidateFigureArtifact(candidateId, artifactId);
    if (artifact == null || !figureArtifactVisible(artifact)) throw new CandidateEvidenceNotFound();
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null || !ALLOWED_IMAGE_TYPES.contains(file.mimeType())) {
      throw new CandidateEvidenceNotFound();
    }
    long maximum =
        "question_figure".equals(artifact.artifactType()) ? MAX_IMAGE_BYTES : MAX_EVIDENCE_BYTES;
    if (file.sizeBytes() > maximum) throw new CandidateEvidenceVerificationFailed();
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            file.mimeType(),
            file.sizeBytes(),
            artifact.checksum(),
            file.originalFilename());
    return open(asset, null, CandidateEvidenceNotFound::new);
  }

  /** 产物是否对候选可见：mineru 原图直接可见，question_figure 需来源元数据齐备。 */
  private static boolean figureArtifactVisible(AssetQueries.ArtifactRow artifact) {
    if ("mineru_image".equals(artifact.artifactType())) return true;
    if (!"question_figure".equals(artifact.artifactType())) return false;
    JsonNode metadata = parse(artifact.metadataJson());
    String derivedFrom = text(metadata, "derived_from");
    return !blank(text(metadata, "source_part_id"))
        && !blank(text(metadata, "bundle_hash"))
        && !blank(text(metadata, "question_key"))
        && ("confirmed_part_png".equals(derivedFrom) || "zjw_content_asset".equals(derivedFrom));
  }

  /**
   * 逐题裁剪 PDF：先按哈希在确认材料或草稿里定位 bundle，再核修订号与产物摘要。
   *
   * <p>对照 Python {@code region_review.bundle_pdf} → {@code region_review_v2._authorized_bundle} →
   * {@code crop_pdf_bytes}。确认材料的可用性判定（active、三个修订号一致、schema 版本）与 {@code load_confirmed_bundle}
   * 一致；命中不了任何 bundle 一律按哈希不一致处理。
   */
  @Transactional(readOnly = true)
  public Served openBundlePdf(UUID jobId, String questionKey, String bundleHash, Integer revision) {
    AssetQueries.JobRow job = requireJob(jobId, identity());
    JsonNode regions = parse(job.regionsJson());
    if (regions == null || !regions.isObject()) throw new RegionsUnavailable();
    JsonNode bundle = authorizedBundle(regions, questionKey, bundleHash, revision);
    AssetQueries.ArtifactRow artifact =
        assets.artifact(UUID.fromString(text(bundle, "crop_pdf_artifact_id")));
    if (artifact == null || !"question_crop_pdf".equals(artifact.artifactType())) {
      throw new MaterialArtifactMissing();
    }
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    String expectedSha = text(bundle, "crop_pdf_sha256");
    if (file == null
        || !"application/pdf".equals(file.mimeType())
        || file.sizeBytes() > MAX_ASSET_BYTES
        || !expectedSha.equals(file.sha256())) {
      throw new MaterialArtifactChanged();
    }
    if (revision != null) {
      JsonNode metadata = parse(artifact.metadataJson());
      int recorded =
          metadata != null && metadata.hasNonNull("revision")
              ? metadata.get("revision").asInt()
              : -1;
      if (revision != recorded && revision != bundle.path("region_revision").asInt()) {
        throw new CropPreviewStale();
      }
    }
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            "application/pdf",
            file.sizeBytes(),
            expectedSha,
            file.originalFilename());
    return open(asset, null, MaterialArtifactMissing::new);
  }

  /**
   * 逐题裁剪图片：与 PDF 共用授权链，再按片段 ID 定位该片段的预览产物。
   *
   * <p>对照 Python {@code bundle_image} → {@code bundle_part} + {@code preview_bytes}。片段 ID 含分隔符、
   * 为空或命中数不为 1 都按片段不存在处理。
   */
  @Transactional(readOnly = true)
  public Served openBundleImage(
      UUID jobId, String questionKey, String partId, String bundleHash, Integer revision) {
    JwtIdentity.Identity actor = identity();
    AssetQueries.JobRow job = requireJob(jobId, actor);
    JsonNode regions = parse(job.regionsJson());
    if (regions == null || !regions.isObject()) throw new RegionsUnavailable();
    JsonNode bundle = authorizedBundle(regions, questionKey, bundleHash, revision);
    JsonNode part = bundlePart(bundle, partId);
    AssetQueries.ArtifactRow artifact =
        assets.artifact(UUID.fromString(text(part, "image_artifact_id")));
    if (artifact == null || !"question_crop_preview".equals(artifact.artifactType())) {
      throw new MaterialArtifactMissing();
    }
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null
        || !"image/png".equals(file.mimeType())
        || file.sizeBytes() > MAX_ASSET_BYTES) {
      throw new MaterialArtifactMissing();
    }
    if (revision != null) {
      JsonNode metadata = parse(artifact.metadataJson());
      int recorded =
          metadata != null && metadata.hasNonNull("revision")
              ? metadata.get("revision").asInt()
              : -1;
      if (revision != recorded && revision != bundle.path("region_revision").asInt()) {
        throw new CropPreviewStale();
      }
    }
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            "image/png",
            file.sizeBytes(),
            text(part, "image_sha256"),
            file.originalFilename());
    return open(asset, null, MaterialArtifactMissing::new);
  }

  /**
   * 逐题配图：授权链同 PDF，再核配图在当前材料包里唯一，并按条目的 {@code asset_kind} 决定产物类型。
   *
   * <p>响应的 MIME 由**字节魔数**决定而不是文件行的 MIME，对照 Python {@code _figure_response}。
   * 唯一性判定目前只覆盖「授权到的那一份材料包」；Python 的 {@code _current_bundles} 还会并入草稿等 相关包，多包并存时需要补齐。
   */
  @Transactional(readOnly = true)
  public Served openBundleFigure(
      UUID jobId, String questionKey, String figureId, String bundleHash, Integer revision) {
    AssetQueries.JobRow job = requireJob(jobId, identity());
    JsonNode regions = parse(job.regionsJson());
    if (regions == null || !regions.isObject()) throw new RegionsUnavailable();
    JsonNode bundle = authorizedBundle(regions, questionKey, bundleHash, revision);
    JsonNode figure = figureRecord(bundle, figureId);
    boolean mineru = "mineru_image".equals(text(figure, "asset_kind"));
    AssetQueries.ArtifactRow artifact =
        assets.artifact(UUID.fromString(text(figure, "artifact_id")));
    String expectedType = mineru ? "mineru_image" : "question_figure";
    if (artifact == null || !expectedType.equals(artifact.artifactType())) {
      throw new FigureNotFound();
    }
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null || !ALLOWED_IMAGE_TYPES.contains(file.mimeType())) throw new FigureNotFound();
    String expectedSha = text(figure, "sha256");
    if (!expectedSha.equals(file.sha256())) throw new MaterialArtifactChanged();
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            file.mimeType(),
            file.sizeBytes(),
            expectedSha,
            file.originalFilename());
    Served served = open(asset, null, FigureNotFound::new);
    // MIME 以实读字节的魔数为准，覆盖文件行里的声明值。
    return new Served(
        served.opened(),
        new AuthorizedAsset(
            served.asset().storageKey(),
            magicMime(served.opened()),
            served.asset().expectedSize(),
            served.asset().expectedSha256(),
            served.asset().displayFilename()),
        null);
  }

  /** 按字节魔数判定图片 MIME，对照 Python {@code _figure_response}。 */
  private static String magicMime(OpenedAsset opened) {
    try {
      // 不能走 stream()：那个流关闭时会连带关掉底层句柄，后续发送就没得读了。
      byte[] head = opened.head(12);
      if (startsWith(head, new byte[] {(byte) 0x89, 'P', 'N', 'G', 0x0d, 0x0a, 0x1a, 0x0a})) {
        return "image/png";
      }
      if (startsWith(head, new byte[] {(byte) 0xff, (byte) 0xd8, (byte) 0xff})) return "image/jpeg";
      if (startsWith(head, new byte[] {'G', 'I', 'F', '8'})) return "image/gif";
      if (startsWith(head, new byte[] {'R', 'I', 'F', 'F'})
          && head.length >= 12
          && new String(head, 8, 4, java.nio.charset.StandardCharsets.US_ASCII).equals("WEBP")) {
        return "image/webp";
      }
      return "application/octet-stream";
    } catch (IOException error) {
      return "application/octet-stream";
    }
  }

  private static boolean startsWith(byte[] value, byte[] prefix) {
    if (value.length < prefix.length) return false;
    for (int index = 0; index < prefix.length; index++) {
      if (value[index] != prefix[index]) return false;
    }
    return true;
  }

  /**
   * 已确认来源包的配图：与 imports-21 同一条读取链，但 {@code bundle_hash} 可省略。
   *
   * <p>省略时取「当前确认版本」，对照 Python {@code _current_confirmed}：它把内部任何失败统一折叠成
   * 409「材料不是当前确认版本」——所以「无哈希但无确认」是 409 而不是 404。
   */
  @Transactional(readOnly = true)
  public Served openConfirmedBundleFigure(
      UUID jobId, String questionKey, String figureId, String bundleHash, Integer revision) {
    AssetQueries.JobRow job = requireJob(jobId, identity());
    JsonNode regions = parse(job.regionsJson());
    JsonNode bundle;
    if (bundleHash == null) {
      bundle = currentConfirmed(regions, questionKey);
      if (bundle == null) throw new ConfirmedBundleUnavailable();
      if (revision != null && revision != bundle.path("region_revision").asInt()) {
        throw new MaterialRevisionStale();
      }
    } else {
      if (regions == null || !regions.isObject()) throw new ConfirmedBundleUnavailable();
      bundle = authorizedBundle(regions, questionKey, bundleHash, revision);
    }
    JsonNode figure = figureRecord(bundle, figureId);
    boolean mineru = "mineru_image".equals(text(figure, "asset_kind"));
    AssetQueries.ArtifactRow artifact =
        assets.artifact(UUID.fromString(text(figure, "artifact_id")));
    String expectedType = mineru ? "mineru_image" : "question_figure";
    if (artifact == null || !expectedType.equals(artifact.artifactType()))
      throw new FigureNotFound();
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null || !ALLOWED_IMAGE_TYPES.contains(file.mimeType())) throw new FigureNotFound();
    String expectedSha = text(figure, "sha256");
    if (!expectedSha.equals(file.sha256())) throw new MaterialArtifactChanged();
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            file.mimeType(),
            file.sizeBytes(),
            expectedSha,
            file.originalFilename());
    Served served = open(asset, null, FigureNotFound::new);
    return new Served(
        served.opened(),
        new AuthorizedAsset(
            served.asset().storageKey(),
            magicMime(served.opened()),
            served.asset().expectedSize(),
            served.asset().expectedSha256(),
            served.asset().displayFilename()),
        null);
  }

  /**
   * 候选来源材料：先走候选授权链，再按候选记录的 question_key + bundle_hash 定位材料包。
   *
   * <p>对照 Python {@code read_source_material}。{@code partId} 为 null 时返回逐题 PDF（核 {@code
   * crop_pdf_sha256}），否则返回该片段的 PNG（part_id 必须匹配 {@code ^[A-Za-z0-9_-]{1,64}$}，核 {@code
   * image_sha256}）。响应不带 Content-Disposition。
   */
  @Transactional
  public Served openCandidateSourceMaterial(UUID candidateId, String partId) {
    JwtIdentity.Identity actor = identity();
    reviews.authorizeCandidate(candidateId, actor);
    AssetQueries.CandidateEvidence evidence = assets.candidateEvidence(candidateId);
    if (evidence == null) throw new CandidateEvidenceNotFound();
    AssetQueries.JobRow job = assets.importJob(evidence.importJobId());
    JsonNode regions = job == null ? null : parse(job.regionsJson());
    JsonNode bundle = currentConfirmed(regions, evidence.questionKey());
    if (bundle == null) throw new CandidateBundleConflict();
    if (partId == null) {
      String expectedSha = text(bundle, "crop_pdf_sha256");
      AssetQueries.ArtifactRow artifact =
          assets.artifact(UUID.fromString(text(bundle, "crop_pdf_artifact_id")));
      if (artifact == null || !"question_crop_pdf".equals(artifact.artifactType())) {
        throw new CandidateEvidenceNotFound();
      }
      AssetQueries.FileRow file = assets.file(artifact.fileId());
      if (file == null || !"application/pdf".equals(file.mimeType())) {
        throw new CandidateEvidenceNotFound();
      }
      if (expectedSha == null || !expectedSha.equals(file.sha256())) {
        throw new CandidateEvidenceVerificationFailed();
      }
      AuthorizedAsset asset =
          new AuthorizedAsset(
              file.storageKey(),
              "application/pdf",
              file.sizeBytes(),
              expectedSha,
              file.originalFilename());
      return open(asset, null, CandidateEvidenceNotFound::new);
    }
    if (!PART_ID.matcher(partId).matches()) throw new SourcePartInvalid();
    JsonNode parts = bundle.get("parts");
    int index = -1;
    JsonNode matched = null;
    if (parts != null && parts.isArray()) {
      for (int position = 0; position < parts.size(); position++) {
        if (partId.equals(text(parts.get(position), "part_id"))) {
          index = position;
          matched = parts.get(position);
        }
      }
    }
    if (index < 0) throw new CandidateEvidenceNotFound();
    String expectedSha = text(matched, "image_sha256");
    AssetQueries.ArtifactRow artifact =
        assets.artifact(UUID.fromString(text(matched, "image_artifact_id")));
    if (artifact == null || !"question_crop_preview".equals(artifact.artifactType())) {
      throw new CandidateEvidenceVerificationFailed();
    }
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null || !"image/png".equals(file.mimeType())) {
      throw new CandidateEvidenceVerificationFailed();
    }
    if (expectedSha == null || !expectedSha.equals(file.sha256())) {
      throw new CandidateEvidenceVerificationFailed();
    }
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(), "image/png", file.sizeBytes(), expectedSha, file.originalFilename());
    return open(asset, null, CandidateEvidenceNotFound::new);
  }

  /**
   * 逐题裁剪预览图：按题号与片段序号返回预览 PNG。
   *
   * <p>对照 Python {@code question_preview}。给了 {@code bundle_hash} 时必须命中草稿或确认材料， 否则 409；片段序号越界是
   * 400；题目没有裁剪清单是 404。
   */
  @Transactional(readOnly = true)
  public Served openQuestionPreview(
      UUID jobId, String questionKey, int part, Integer revision, String bundleHash) {
    AssetQueries.JobRow job = requireJob(jobId, identity());
    JsonNode regions = parse(job.regionsJson());
    if (regions == null || !regions.isObject()) throw new RegionsUnavailable();
    if (bundleHash != null) {
      JsonNode drafts = regions.get("draft_bundles");
      JsonNode draft = drafts != null && drafts.isObject() ? drafts.get(questionKey) : null;
      boolean matchesDraft =
          draft != null && draft.isObject() && bundleHash.equals(text(draft, "bundle_hash"));
      if (!matchesDraft && confirmedEntry(regions, questionKey, bundleHash) == null) {
        throw new PreviewHashMismatch();
      }
    }
    JsonNode crops = regions.get("crops");
    JsonNode crop = crops != null && crops.isObject() ? crops.get(questionKey) : null;
    if (crop == null || !crop.isObject()) throw new CropNotFound();
    JsonNode ids = crop.get("preview_artifact_ids");
    if (part < 0 || ids == null || !ids.isArray() || part >= ids.size()) {
      throw new CropPartMissing();
    }
    AssetQueries.ArtifactRow artifact = assets.artifact(UUID.fromString(ids.get(part).asText()));
    if (artifact == null || !"question_crop_preview".equals(artifact.artifactType())) {
      throw new MaterialArtifactMissing();
    }
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null || !"image/png".equals(file.mimeType())) throw new MaterialArtifactMissing();
    if (revision != null) {
      JsonNode metadata = parse(artifact.metadataJson());
      int recorded =
          metadata != null && metadata.hasNonNull("revision")
              ? metadata.get("revision").asInt()
              : -1;
      int current = regions.path("revision").asInt();
      if (revision != recorded && revision != current) throw new CropPreviewStale();
    }
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            "image/png",
            file.sizeBytes(),
            file.sha256(),
            file.originalFilename());
    return open(asset, null, MaterialArtifactMissing::new);
  }

  /** 裁剪预览与材料摘要不一致：与 Python 同码同消息。 */
  public static final class PreviewHashMismatch extends RuntimeException {}

  /** 题目裁剪不存在：与 Python 同码同消息。 */
  public static final class CropNotFound extends RuntimeException {}

  /** 裁剪片段不存在：与 Python 同码同消息。 */
  public static final class CropPartMissing extends RuntimeException {}

  /** 候选来源材料包冲突：与 Python 同码同消息。 */
  public static final class CandidateBundleConflict extends RuntimeException {}

  /** 片段编号非法：与 Python 同码同消息。 */
  public static final class SourcePartInvalid extends RuntimeException {}

  /** 当前确认版本；任何一步不成立都返回 null，由调用方折叠成同一条 409。 */
  private JsonNode currentConfirmed(JsonNode regions, String questionKey) {
    if (regions == null || !regions.isObject()) return null;
    try {
      JsonNode entry = confirmedEntry(regions, questionKey, null);
      return entry == null ? null : readBundleDocument(entry);
    } catch (RuntimeException error) {
      return null;
    }
  }

  /** 配图 ID 的形状判定与唯一命中，对照 Python {@code figure_is_unique} + {@code figure_record}。 */
  private static JsonNode figureRecord(JsonNode bundle, String figureId) {
    if (figureId == null
        || figureId.isEmpty()
        || figureId.contains("/")
        || figureId.contains("\\")
        || ".".equals(figureId)
        || "..".equals(figureId)) {
      throw new FigureNotFound();
    }
    JsonNode figures = bundle.get("figure_assets");
    JsonNode found = null;
    int matches = 0;
    if (figures != null && figures.isArray()) {
      for (JsonNode item : figures) {
        if (figureId.equals(text(item, "figure_id"))) {
          found = item;
          matches++;
        }
      }
    }
    if (matches != 1) throw new FigureNotFound();
    return found;
  }

  /** 片段 ID 的形状判定与唯一命中，对照 Python {@code bundle_part}。 */
  private static JsonNode bundlePart(JsonNode bundle, String partId) {
    if (partId == null
        || partId.isEmpty()
        || partId.contains("/")
        || partId.contains("\\")
        || ".".equals(partId)
        || "..".equals(partId)) {
      throw new PartNotFound();
    }
    JsonNode parts = bundle.get("parts");
    JsonNode found = null;
    int matches = 0;
    if (parts != null && parts.isArray()) {
      for (JsonNode part : parts) {
        if (partId.equals(text(part, "part_id"))) {
          found = part;
          matches++;
        }
      }
    }
    if (matches != 1) throw new PartNotFound();
    return found;
  }

  /** 任务存在性与审核者判定；两个材料入口共用。 */
  private AssetQueries.JobRow requireJob(UUID jobId, JwtIdentity.Identity actor) {
    AssetQueries.JobRow job = assets.importJob(jobId);
    if (job == null) throw new ImportJobNotFound();
    if (!"admin".equals(actor.role())) {
      if (!"initial_import".equals(job.jobType())
          || job.batchCreatedBy() == null
          || !job.batchCreatedBy().equals(String.valueOf(actor.userId()))) {
        throw new ImportCropDenied();
      }
    }
    return job;
  }

  /** 按哈希与修订号解析出确认材料或草稿 bundle。 */
  private JsonNode authorizedBundle(
      JsonNode regions, String questionKey, String bundleHash, Integer revision) {
    JsonNode entry = confirmedEntry(regions, questionKey, bundleHash);
    if (entry == null) {
      JsonNode drafts = regions.get("draft_bundles");
      JsonNode draft = drafts != null && drafts.isObject() ? drafts.get(questionKey) : null;
      if (draft != null && draft.isObject() && bundleHash.equals(text(draft, "bundle_hash"))) {
        entry = draft;
      }
    }
    if (entry == null) throw new MaterialHashMismatch();
    // questions[key] 只是条目：真正的 bundle JSON 存在它指向的 question_source_bundle 产物里。
    JsonNode bundle = readBundleDocument(entry);
    if (bundle == null) throw new MaterialHashMismatch();
    if (revision != null && revision != bundle.path("region_revision").asInt()) {
      throw new MaterialRevisionStale();
    }
    return bundle;
  }

  /** 读取条目指向的 bundle 产物并解析 JSON；任何一步失败都返回 null，由调用方按哈希不一致处理。 */
  private JsonNode readBundleDocument(JsonNode entry) {
    String artifactId = text(entry, "artifact_id");
    if (artifactId == null) return null;
    AssetQueries.ArtifactRow artifact;
    try {
      artifact = assets.artifact(UUID.fromString(artifactId));
    } catch (IllegalArgumentException error) {
      return null;
    }
    if (artifact == null || !"question_source_bundle".equals(artifact.artifactType())) return null;
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if (file == null) return null;
    try (OpenedAsset opened =
        reader.open(
            new AuthorizedAsset(
                file.storageKey(),
                file.mimeType(),
                file.sizeBytes(),
                artifact.checksum(),
                file.originalFilename()))) {
      try (java.io.InputStream stream = opened.stream()) {
        return JSON.readTree(stream.readAllBytes());
      }
    } catch (AuthorizedAssetReader.StorageAccessException | IOException error) {
      return null;
    }
  }

  /** 确认材料：active、schema 版本匹配、三个修订号一致，且题目条目的哈希命中请求值。 */
  private static JsonNode confirmedEntry(JsonNode regions, String questionKey, String bundleHash) {
    JsonNode bundles = regions.get("bundles");
    JsonNode revision = regions.get("revision");
    JsonNode confirmed = regions.get("confirmed_revision");
    if (bundles == null
        || !bundles.isObject()
        || !bundles.path("active").asBoolean(false)
        || !SCHEMA_VERSION.equals(text(bundles, "schema_version"))
        || revision == null
        || confirmed == null
        || !confirmed.equals(revision)
        || !confirmed.equals(bundles.get("confirmed_revision"))) {
      return null;
    }
    JsonNode questions = bundles.get("questions");
    JsonNode entry = questions != null && questions.isObject() ? questions.get(questionKey) : null;
    if (entry == null || !entry.isObject()) return null;
    // bundleHash 为 null 表示「只要当前确认版本」，不比对哈希（imports-22 省略哈希时走这条）。
    if (bundleHash != null && !bundleHash.equals(text(entry, "bundle_hash"))) return null;
    return entry;
  }

  /** 当前请求身份；SecurityConfig 已保证受保护入口必然存在身份。 */
  private static JwtIdentity.Identity identity() {
    Authentication authentication = SecurityContextHolder.getContext().getAuthentication();
    if (authentication != null && authentication.getPrincipal() instanceof JwtIdentity.Identity id)
      return id;
    return new JwtIdentity.Identity(null, "user");
  }

  /** 导入任务不存在：与 Python 同码同消息。 */
  public static final class ImportJobNotFound extends RuntimeException {}

  /** 非管理员且不是该批次的创建者：与 Python 同码同消息。 */
  public static final class ImportCropDenied extends RuntimeException {}

  /** 任务还没有裁剪清单：与 Python 同码同消息。 */
  public static final class RegionsUnavailable extends RuntimeException {}

  /** 材料摘要与当前版本不一致：与 Python 同码同消息。 */
  public static final class MaterialHashMismatch extends RuntimeException {}

  /** 材料修订已过期：与 Python 同码同消息。 */
  public static final class MaterialRevisionStale extends RuntimeException {}

  /** 材料产物不存在：与 Python 同码同消息。 */
  public static final class MaterialArtifactMissing extends RuntimeException {}

  /** 材料产物类型或摘要不符：与 Python 同码同消息。 */
  public static final class MaterialArtifactChanged extends RuntimeException {}

  /** 无哈希且取不到当前确认版本：与 Python 同码同消息。 */
  public static final class ConfirmedBundleUnavailable extends RuntimeException {}

  /** 配图不存在：与 Python 同码同消息。 */
  public static final class FigureNotFound extends RuntimeException {}

  /** 题目片段不存在：与 Python 同码同消息。 */
  public static final class PartNotFound extends RuntimeException {}

  /** 裁剪预览已过期：与 Python 同码同消息。 */
  public static final class CropPreviewStale extends RuntimeException {}

  /** 候选来源证据不可用：与 Python 同码同消息。 */
  public static final class CandidateEvidenceNotFound extends RuntimeException {}

  /** 候选来源证据的字节与记录不符：与 Python 同码同消息。 */
  public static final class CandidateEvidenceVerificationFailed extends RuntimeException {}

  /** 题图不可用：与 Python 同码同消息。 */
  public static final class QuestionFigureNotFound extends RuntimeException {}

  /** 题图来源或字节与授权时记录不符：与 Python 同码同消息。 */
  public static final class QuestionFigureVerificationFailed extends RuntimeException {}

  /** 试卷标准 PDF 不可用：与 Python 同码同消息。 */
  public static final class StandardPdfNotFound extends RuntimeException {}

  /** 字节与授权时记录的不一致：与 Python {@code VERSION_CONFLICT} 同码。 */
  public static final class VersionConflict extends RuntimeException {}

  /** 平台不支持安全打开：失败关闭，不用普通读取顶上。 */
  public static final class StorageUnavailable extends RuntimeException {}
}
