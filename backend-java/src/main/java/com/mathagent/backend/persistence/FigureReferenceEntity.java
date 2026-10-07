/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/persistence/FigureReferenceEntity.java）。
 */
package com.mathagent.backend.persistence;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.Id;
import jakarta.persistence.IdClass;
import jakarta.persistence.Table;
import java.io.Serializable;
import java.util.Objects;
import java.util.UUID;
import org.hibernate.annotations.Immutable;

/**
 * question_figure_references 的读投影：正式题目的题图归属按 position 保序。
 *
 * <p>role 允许为空，且“显式 NULL”与“未分类”在响应里都表现为没有 role 字段（对照 Python _row_value）。
 */
@Entity
@Immutable
@Table(name = "question_figure_references")
@IdClass(FigureReferenceEntity.Key.class)
public class FigureReferenceEntity {
  @Id
  @Column(name = "question_id")
  UUID questionId;

  // 主键由 (question_id, position) 组成，position 决定题图在题目内的顺序。
  @Id
  @Column(name = "position")
  Integer position;

  @Column(name = "artifact_id")
  UUID artifactId;

  @Column(name = "path")
  String path;

  @Column(name = "role")
  String role;

  /** JPA 需要的无参构造；实例只由查询加载，不由本类创建。 */
  public FigureReferenceEntity() {}

  // 以下为只读字段访问器；列名见各自的 @Column 声明。
  public UUID getQuestionId() {
    return questionId;
  }

  public Integer getPosition() {
    return position;
  }

  public UUID getArtifactId() {
    return artifactId;
  }

  public String getPath() {
    return path;
  }

  public String getRole() {
    return role;
  }

  /** 复合主键；只用于只读投影。 */
  public static final class Key implements Serializable {
    private UUID questionId;
    private Integer position;

    /** JPA 需要的无参构造。 */
    public Key() {}

    @Override
    public boolean equals(Object other) {
      if (this == other) return true;
      if (!(other instanceof Key key)) return false;
      return Objects.equals(questionId, key.questionId) && Objects.equals(position, key.position);
    }

    @Override
    public int hashCode() {
      return Objects.hash(questionId, position);
    }
  }
}
