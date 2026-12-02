// ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
// ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========

import logoBlack from '@/assets/logo/logo_black.png';
import logoWhite from '@/assets/logo/logo_white.png';
import { useAuthStore } from '@/store/authStore';
import Appearance from '../Appearance';
import General from '../General';
import Privacy from '../Privacy';
import { SettingsRow, SettingsRowGroup } from '../SettingsRowGroup';
import SettingsSectionPage from '../SettingsSectionPage';

export function AboutSettings() {
  const appearance = useAuthStore((state) => state.appearance);
  const logoSrc = appearance === 'dark' ? logoWhite : logoBlack;

  return (
    <SettingsSectionPage>
      <SettingsRowGroup>
        {/* Brand mark only: this build has no public website to link to. */}
        <SettingsRow
          title="LunaeAI"
          action={<img src={logoSrc} alt="LunaeAI" className="h-7 w-auto" />}
        />
      </SettingsRowGroup>
    </SettingsSectionPage>
  );
}

export default function SettingsOverview() {
  return (
    <div className="flex w-full flex-col gap-4 py-4 [&>section]:py-0">
      <General />
      <Appearance />
      <Privacy />
      <AboutSettings />
    </div>
  );
}
