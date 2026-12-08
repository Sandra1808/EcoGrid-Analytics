package EcoGrid.service;

import EcoGrid.dao.UsuarioRepository;
import EcoGrid.dto.UsuarioResponse;
import EcoGrid.entity.Usuario;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import EcoGrid.dao.RoleRepository;
import EcoGrid.entity.Role;

import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.Locale;
import java.util.List;

@Service
public class UsuariosService {

    private final UsuarioRepository repository;
    private final RoleRepository roleRepository;
    private final String cif;
    private final PasswordEncoder passwordEncoder;

    public UsuariosService(
            UsuarioRepository repository,
            RoleRepository roleRepository,
            PasswordEncoder passwordEncoder,
            @Value("${app.tenant.cif:}") String cif) {
        this.repository = repository;
        this.roleRepository = roleRepository;
        this.passwordEncoder = passwordEncoder;
        this.cif = cif;
    }

    @Transactional(readOnly = true)
    public List<UsuarioResponse> listar() {
        if (cif.isBlank()) {
            throw new ResponseStatusException(
                    HttpStatus.SERVICE_UNAVAILABLE,
                    "Configura app.tenant.cif para consultar los usuarios");
        }

        return repository.findByCifOrderByNombreAsc(cif)
                .stream()
                .map(usuario -> new UsuarioResponse(
                        usuario.getId(),
                        usuario.getNombre(),
                        usuario.getEmail(),
                        usuario.getCif(),
                        usuario.getIdrol().getRol(),
                        Boolean.TRUE.equals(usuario.getActivo())
                                ? "Activo"
                                : "Inactivo",
                        usuario.getFeccreacion()))
                .toList();
    }
    private Role buscarRolPermitido(String rolSolicitado) {
        String rol = rolSolicitado.trim().toUpperCase(Locale.ROOT);

        if (!rol.equals("ANALISTA") && !rol.equals("GESTOR")) {
            throw new ResponseStatusException(
                    HttpStatus.BAD_REQUEST,
                    "Solo se pueden crear usuarios con rol ANALISTA o GESTOR");
        }

        return roleRepository.findByRolIgnoreCase(rol)
                .orElseThrow(() -> new ResponseStatusException(
                        HttpStatus.SERVICE_UNAVAILABLE,
                        "El rol solicitado no está configurado en la base de datos"));
    }
    @Transactional
    public UsuarioResponse crear(
            String nombre, String email, String rol, String password) {

        if (cif.isBlank()) {
            throw new ResponseStatusException(
                    HttpStatus.SERVICE_UNAVAILABLE,
                    "Configura app.tenant.cif para crear usuarios");
        }

        if (password.getBytes(StandardCharsets.UTF_8).length > 72) {
            throw new ResponseStatusException(
                    HttpStatus.BAD_REQUEST,
                    "La contraseña no puede superar 72 bytes en UTF-8");
        }

        String emailNormalizado = email.trim().toLowerCase(Locale.ROOT);
        Role rolPermitido = buscarRolPermitido(rol);

        if (repository.existsByCifAndEmailIgnoreCase(cif, emailNormalizado)) {
            throw new ResponseStatusException(
                    HttpStatus.CONFLICT,
                    "Ya existe un usuario con ese email en la empresa");
        }

        Usuario usuario = new Usuario();
        usuario.setNombre(nombre.trim());
        usuario.setEmail(emailNormalizado);
        usuario.setCif(cif);
        usuario.setIdrol(rolPermitido);
        usuario.setPasswdHash(passwordEncoder.encode(password));
        usuario.setActivo(true);
        usuario.setFeccreacion(LocalDateTime.now());

        Usuario guardado = repository.save(usuario);

        return new UsuarioResponse(
                guardado.getId(),
                guardado.getNombre(),
                guardado.getEmail(),
                guardado.getCif(),
                rolPermitido.getRol(),
                "Activo",
                guardado.getFeccreacion());
    }
}