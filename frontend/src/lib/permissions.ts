import type { Membership, Project, Role } from './types';

export function isManagerRole(role: Role | null | undefined): boolean {
  return role === 'owner' || role === 'admin';
}

/** Global management capability: any owner/admin membership grants it. */
export function canManage(memberships: Membership[]): boolean {
  return memberships.some((m) => isManagerRole(m.role));
}

export function highestRole(memberships: Membership[]): Role {
  if (memberships.some((m) => m.role === 'owner')) return 'owner';
  if (memberships.some((m) => m.role === 'admin')) return 'admin';
  return 'member';
}

export function roleForOrg(memberships: Membership[], organizationId: string | null | undefined): Role {
  if (!organizationId) return highestRole(memberships);
  const match = memberships.find((m) => m.organization_id === organizationId);
  if (match) return match.role;
  return highestRole(memberships);
}

/**
 * Project-level permission check. The v0.1 project payload scopes ownership to
 * the caller's organization; when an explicit organization id is present we
 * check that membership, otherwise any owner/admin membership applies.
 */
export function canManageProject(project: Project | null | undefined, memberships: Membership[]): boolean {
  if (!project) return canManage(memberships);
  return isManagerRole(roleForOrg(memberships, project.organization_id));
}

export function roleLabel(role: Role): string {
  switch (role) {
    case 'owner':
      return 'Owner';
    case 'admin':
      return 'Admin';
    default:
      return 'Member';
  }
}

export function permissionReason(role: Role | null | undefined, action = 'perform this action'): string {
  if (isManagerRole(role)) return '';
  return `Your organization role is Member (read-only). Ask an owner or admin to ${action}.`;
}
