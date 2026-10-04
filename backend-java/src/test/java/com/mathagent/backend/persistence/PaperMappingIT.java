package com.mathagent.backend.persistence;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import com.mathagent.backend.support.IsolatedPostgres;
import java.sql.SQLException;
import java.time.Instant;
import java.util.UUID;
import org.hibernate.cfg.Configuration;
import org.junit.jupiter.api.Test;

/** Real PostgreSQL only; fixture ownership and migration remain with the isolated adapter. */
class PaperMappingIT {
  @Test
  void mapsAlembicPaperWithoutDdlOrOwnerCredentials() throws Exception {
    var database = new IsolatedPostgres();
    try (var connection = database.connect();
        var statement = connection.createStatement()) {
      SQLException denied =
          assertThrows(
              SQLException.class,
              () -> statement.executeUpdate("INSERT INTO papers DEFAULT VALUES"));
      assertEquals("42501", denied.getSQLState());
    }
    var configuration = new Configuration().addAnnotatedClass(PaperEntity.class);
    configuration.setProperty("hibernate.connection.url", database.value("jdbc"));
    configuration.setProperty("hibernate.connection.username", database.value("user"));
    configuration.setProperty("hibernate.connection.password", database.value("password"));
    configuration.setProperty("hibernate.hbm2ddl.auto", "none");
    configuration.setProperty("hibernate.show_sql", "false");
    try (var factory = configuration.buildSessionFactory();
        var session = factory.openSession()) {
      session.setDefaultReadOnly(true);
      UUID id = UUID.fromString("20000000-0000-0000-0000-000000000002");
      PaperEntity paper = session.find(PaperEntity.class, id);
      assertNotNull(paper);
      assertEquals(id, paper.getId());
      assertEquals("S1-02隔离映射", paper.getPaperTitle());
      assertNull(paper.getExamYear());
      assertNull(paper.getCurrentResultJobId());
      assertNull(paper.getStandardFileId());
      assertEquals(7, paper.getVersion());
      assertEquals(Instant.parse("2026-01-01T00:00:00Z"), paper.getCreatedAt().toInstant());
      assertEquals(Instant.parse("2026-01-02T00:00:00Z"), paper.getUpdatedAt().toInstant());
    }
  }
}
