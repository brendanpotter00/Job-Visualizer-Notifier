// Drives the app that `./local up` started. See SKILL.md.
import path from 'node:path';
import { baseConfig } from '../../../../e2e/shared/playwright/playwright.config';

export default baseConfig(__dirname, path.join(__dirname, '../artifacts/playwright'));
