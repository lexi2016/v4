import { describe, expect, it } from 'vitest';
import { validateManagerWorkspace } from '../../api/managerWorkspace';
import { renderAnnouncementObservation } from '../announcementObservation';
import { eastmoneyFixtureDate, makeEastmoneyWorkspaceContractFixture } from './fixtures/eastmoneyWorkspaceContract.fixture';

describe('Eastmoney workspace readback contract', () => {
  it('validates a synthetic workspace response and renders the complete announcement bodies', () => {
    const payload = makeEastmoneyWorkspaceContractFixture();
    expect(() => validateManagerWorkspace(payload, eastmoneyFixtureDate)).not.toThrow();

    const validated = validateManagerWorkspace(payload, eastmoneyFixtureDate);
    const host = document.createElement('section');
    renderAnnouncementObservation(host, validated.announcement_observation as any);
    const documents = (validated.announcement_observation as any).eastmoney_hk_documents;
    expect(documents).toHaveLength(2);
    expect(host.textContent).toContain('东方财富港股公告');
    expect(host.querySelectorAll('[data-eastmoney-announcement]')).toHaveLength(2);
    for (const doc of documents) {
      const article = host.querySelector(`[data-eastmoney-announcement="${doc.event_id}"]`)!;
      const renderedPages = [...article.querySelectorAll('[data-eastmoney-body-page] pre')]
        .map((page) => page.textContent || '');
      expect(renderedPages).toHaveLength(doc.content_page_count);
      expect(renderedPages.join('\n\n')).toBe(doc.body_text);
    }
  });
});
